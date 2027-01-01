"""Bounded, deterministic parsing for authorized UTF-8 research exports."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
import json
import re
from unicodedata import normalize

from .contracts import ContractError, opaque_id
from .drive import DocumentFormat

MAX_DOCUMENT_BYTES = 256 * 1024
MAX_UNIT_CHARS = 8_000
MAX_UNITS = 512
_HEADING = re.compile(r" {0,3}#{1,6}\s+\S")


def search_key(text: str) -> str:
    """Fold Unicode spelling variants for matching without changing cited text."""
    return " ".join(normalize("NFKC", text).casefold().split())


class DocumentError(ValueError):
    """A stable quarantine reason that carries no document data."""


@dataclass(frozen=True, slots=True)
class ResearchUnit:
    locator: str
    text: str
    claim_id: str | None = None
    statement_digest: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    units: tuple[ResearchUnit, ...]
    sha256: str
    normalized_sha256: str


def _json_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise DocumentError("duplicate_json_field")
        result[key] = value
    return result


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _structured(locator: str, value: object) -> ResearchUnit:
    text = _canonical(value)
    if not isinstance(value, dict) or "claim_id" not in value:
        return ResearchUnit(locator, text)
    claim_id, statement = value["claim_id"], value.get("statement")
    try:
        opaque_id(claim_id, "claim identifier")
    except ContractError:
        raise DocumentError("incomplete_claim") from None
    if not isinstance(statement, str) or not statement.strip():
        raise DocumentError("incomplete_claim")
    scope = value.get("claim_scope")
    language = value.get("claim_language")
    if scope is not None:
        try:
            opaque_id(scope, "claim scope")
        except ContractError:
            raise DocumentError("incomplete_claim") from None
    if language is not None:
        if not isinstance(language, str) or not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}", language):
            raise DocumentError("incomplete_claim")
        language = language.lower()
    if scope is not None or language is not None:
        claim_id = _canonical((claim_id, scope, language))
    # NFC and whitespace folding preserve case, punctuation and units in factual assertions.
    statement_key = " ".join(normalize("NFC", statement).split())
    return ResearchUnit(locator, text, claim_id, sha256(statement_key.encode()).hexdigest())


def _json_units(text: str):
    value = json.loads(text, object_pairs_hook=_json_object)
    if isinstance(value, dict) and value:
        yield _structured("#", value)
    elif isinstance(value, list):
        for ordinal, item in enumerate(value):
            if not isinstance(item, dict) or not item:
                raise DocumentError("incomplete_json_record")
            yield _structured(f"#/{ordinal}", item)
    elif value != {}:
        raise DocumentError("invalid_json_shape")


def _table_units(text: str, delimiter: str):
    reader = csv.reader(StringIO(text, newline=""), delimiter=delimiter, strict=True)
    columns = [search_key(column) for column in next(reader, [])]
    if not columns or not all(columns) or len(set(columns)) != len(columns):
        raise DocumentError("invalid_table_header")
    last = reader.line_num
    for row in reader:
        first, last = last + 1, reader.line_num
        if not row:
            continue
        if len(row) != len(columns) or not any(value.strip() for value in row):
            raise DocumentError("incomplete_table_row")
        yield _structured(f"#L{first}-L{last}", dict(zip(columns, row, strict=True)))


def _text_units(text: str, *, markdown: bool):
    lines = text.split("\n")
    block: list[str] = []
    first = size = 0
    for number, line in enumerate(lines, start=1):
        line = line.rstrip()
        if len(line) > MAX_UNIT_CHARS:
            raise DocumentError("record_size_limit")
        if block and (not line or size + len(line) + 1 > MAX_UNIT_CHARS
                      or (markdown and _HEADING.match(line))):
            yield ResearchUnit(f"#L{first}-L{number - 1}", "\n".join(block))
            block = []
            size = 0
        if line:
            if not block:
                first = number
            block.append(line)
            size += len(line) + (len(block) > 1)
    if block:
        yield ResearchUnit(f"#L{first}-L{len(lines)}", "\n".join(block))


def parse_document(payload: bytes, document_format: DocumentFormat) -> ParsedDocument:
    if len(payload) > MAX_DOCUMENT_BYTES:
        raise DocumentError("document_byte_limit")
    try:
        text = normalize("NFC", payload.decode("utf-8-sig")).replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeError:
        raise DocumentError("invalid_utf8") from None
    if any(ord(char) < 32 and char not in "\n\t" for char in text):
        raise DocumentError("invalid_text_control")

    if document_format is DocumentFormat.JSON:
        records = _json_units(text)
    elif document_format in (DocumentFormat.CSV, DocumentFormat.TSV):
        records = _table_units(text, "," if document_format is DocumentFormat.CSV else "\t")
    elif document_format in (DocumentFormat.MARKDOWN, DocumentFormat.TEXT):
        records = _text_units(text, markdown=document_format is DocumentFormat.MARKDOWN)
    else:
        raise DocumentError("unsupported_document_format")

    unique: dict[str, ResearchUnit] = {}
    claims = {}
    try:
        for number, unit in enumerate(records, start=1):
            if number > MAX_UNITS or len(unit.text) > MAX_UNIT_CHARS:
                raise DocumentError("record_size_limit")
            if unit.claim_id is not None:
                known = claims.setdefault(unit.claim_id, unit.statement_digest)
                if known != unit.statement_digest:
                    raise DocumentError("contradictory_claims_in_document")
            unique.setdefault(unit.text, unit)
        fingerprint = sha256(_canonical(list(unique)).encode()).hexdigest()
    except DocumentError:
        raise
    except (ValueError, UnicodeError, RecursionError, csv.Error):
        raise DocumentError("malformed_document") from None
    if not unique:
        raise DocumentError("empty_document")
    return ParsedDocument(tuple(unique.values()), sha256(payload).hexdigest(), fingerprint)
