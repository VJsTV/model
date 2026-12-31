"""Conservative, cited extraction of labeled project briefs from admitted text."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256
import json
import re
from unicodedata import normalize
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..contracts import ContractError, EvidenceRef, opaque_id


class Field(StrEnum):
    LOCATION = "location"
    VENUE = "venue"
    TIMEZONE = "timezone"
    DEADLINE = "deadline"
    DATES = "dates"
    LOAD_IN = "load_in"
    REHEARSAL = "rehearsal"
    SHOW = "show"
    TEARDOWN = "teardown"
    FORMAT = "format"
    LANGUAGES = "languages"
    BUDGET = "budget"
    ARTISTIC = "artistic"
    TECHNICAL = "technical"
    DELIVERABLES = "deliverables"
    EQUIPMENT = "equipment"
    CREW = "crew"
    TRAVEL = "travel"
    IP = "intellectual_property"
    EXCLUSIVITY = "exclusivity"
    APPROVAL_OWNER = "approval_owner"
    ELIGIBLE_COUNTRIES = "eligible_countries"
    ELIGIBLE_APPLICANTS = "eligible_applicants"
    ELIGIBLE_SKILLS = "eligible_skills"
    APPLICATION = "application"


class Priority(StrEnum):
    REQUIRED = "required"
    PREFERRED = "preferred"


@dataclass(frozen=True, slots=True)
class Document:
    evidence: EvidenceRef
    body: str = field(repr=False)

    def __post_init__(self):
        if (
            not isinstance(self.evidence, EvidenceRef) or not self.evidence.reviewed
            or not isinstance(self.body, str) or not self.body.strip() or len(self.body) > 48_000
            or len(self.body.splitlines()) > 500
            or any(ord(char) < 32 and char not in "\r\n\t" for char in self.body)
        ):
            raise ContractError("brief requires bounded admitted text")
        try:
            self.body.encode("utf-8")
        except UnicodeError:
            raise ContractError("brief requires valid UTF-8 text") from None

    @property
    def digest(self):
        return sha256(self.body.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True, order=True)
class Citation:
    evidence_id: str
    source_revision: str
    document_sha256: str
    line: int = 0

    def to_wire(self):
        return {
            "evidence_id": self.evidence_id, "source_revision": self.source_revision,
            "document_sha256": self.document_sha256, "line": self.line or None,
        }


@dataclass(frozen=True, slots=True)
class RoleRequirement:
    role: str
    count: int

    def to_wire(self):
        return {"role": self.role, "count": self.count}


@dataclass(frozen=True, slots=True)
class Budget:
    currency: str
    minimum: Decimal
    maximum: Decimal

    def to_wire(self):
        return {"currency": self.currency, "minimum": str(self.minimum), "maximum": str(self.maximum)}


@dataclass(frozen=True, slots=True)
class DateRange:
    start: date
    end: date

    def to_wire(self):
        return {"start": self.start.isoformat(), "end": self.end.isoformat()}


@dataclass(frozen=True, slots=True)
class Location:
    city: str
    country: str

    def to_wire(self):
        return {"city": self.city, "country": self.country}


@dataclass(frozen=True, slots=True)
class Fact:
    field: Field
    priority: Priority
    value: object
    citations: tuple[Citation, ...]

    def to_wire(self):
        return {
            "field": self.field.value, "priority": self.priority.value, "value": _wire(self.value),
            "citations": [item.to_wire() for item in self.citations],
        }


@dataclass(frozen=True, slots=True)
class Question:
    field: Field
    priority: Priority
    code: str
    question: str
    citations: tuple[Citation, ...]

    def to_wire(self):
        return {
            "field": self.field.value, "priority": self.priority.value, "code": self.code,
            "question": self.question,
            "citations": [item.to_wire() for item in self.citations],
        }


@dataclass(frozen=True, slots=True)
class BriefRevision:
    project_id: str
    sources: tuple[Citation, ...]
    facts: tuple[Fact, ...]
    questions: tuple[Question, ...]
    revision: str

    def get(self, name: Field, priority: Priority = Priority.REQUIRED):
        return next((row.value for row in self.facts if row.field is name and row.priority is priority), None)

    def to_wire(self):
        return {
            "schema_version": "1", "project_id": self.project_id, "revision": self.revision,
            "sources": [ref.to_wire() for ref in self.sources],
            "facts": [item.to_wire() for item in self.facts],
            "questions": [item.to_wire() for item in self.questions],
        }


def _wire(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (Budget, DateRange, Location, RoleRequirement)):
        return value.to_wire()
    if isinstance(value, tuple):
        return [_wire(item) for item in value]
    return value


def _normalized(value: str) -> str:
    return "".join(char for char in normalize("NFKD", value.casefold()) if not re.match(r"[\u0300-\u036f]", char))


_ALIASES = {member.value.replace("_", " "): member for member in Field}
_ALIASES.update({
    "lieu": Field.LOCATION, "salle": Field.VENUE, "fuseau": Field.TIMEZONE,
    "date limite": Field.DEADLINE, "representation": Field.SHOW, "installation": Field.LOAD_IN,
    "repetition": Field.REHEARSAL, "demontage": Field.TEARDOWN, "langues": Field.LANGUAGES,
    "artistique": Field.ARTISTIC, "technique": Field.TECHNICAL, "livrables": Field.DELIVERABLES,
    "materiel": Field.EQUIPMENT, "equipe": Field.CREW, "deplacement": Field.TRAVEL,
    "propriete intellectuelle": Field.IP, "exclusivite": Field.EXCLUSIVITY,
    "responsable": Field.APPROVAL_OWNER, "pays eligibles": Field.ELIGIBLE_COUNTRIES,
    "candidats eligibles": Field.ELIGIBLE_APPLICANTS, "competences requises": Field.ELIGIBLE_SKILLS,
    "dossier": Field.APPLICATION, "ip": Field.IP, "crew roles": Field.CREW,
    "artistic requirements": Field.ARTISTIC, "technical requirements": Field.TECHNICAL,
    "application requirements": Field.APPLICATION,
})
_LISTS = {Field.LANGUAGES, Field.ARTISTIC, Field.TECHNICAL, Field.DELIVERABLES,
          Field.EQUIPMENT, Field.APPLICATION, Field.ELIGIBLE_COUNTRIES,
          Field.ELIGIBLE_APPLICANTS, Field.ELIGIBLE_SKILLS}
_TIMES = {Field.DEADLINE, Field.LOAD_IN, Field.REHEARSAL, Field.SHOW, Field.TEARDOWN}
_UNKNOWN = {"unknown", "tbd", "unspecified", "a confirmer", "inconnu", "?"}
_QUESTIONS = {
    Field.LOCATION: "Which city and country host the project?",
    Field.DEADLINE: "What is the submission deadline with its UTC offset or named time zone?",
    Field.DATES: "What is the project date or date range?",
    Field.BUDGET: "What budget or range is approved, and in which currency?",
    Field.ARTISTIC: "What artistic direction or work is required?",
    Field.TECHNICAL: "Which technical requirements must the proposal meet?",
    Field.DELIVERABLES: "Which deliverables are expected?",
    Field.EQUIPMENT: "Which equipment is supplied and which equipment must the crew bring?",
    Field.CREW: "Which crew roles and headcounts are required?",
    Field.TRAVEL: "What travel is required and who covers it?",
    Field.IP: "What usage rights, territory, term and ownership are requested?",
    Field.ELIGIBLE_COUNTRIES: "Which countries are eligible for applicants?",
    Field.ELIGIBLE_APPLICANTS: "Which applicant types are eligible?",
    Field.ELIGIBLE_SKILLS: "Which skills are mandatory for applicants?",
    Field.APPLICATION: "Which materials are required for an application?",
}


def _day(value: str):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("use an ISO date")
    return date.fromisoformat(value)


def _time(value: str, zone: ZoneInfo | None):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?", value) or value.endswith("-00:00"):
        raise ValueError("use an ISO date and time with a known offset or zone")
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is not None:
        if zone and instant.astimezone(zone).utcoffset() != instant.utcoffset():
            raise ValueError("source zone and explicit offset conflict")
        return instant
    if zone is None:
        raise ValueError("local time needs an admitted IANA zone")
    candidates = set()
    for fold in (0, 1):
        possible = instant.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if possible.astimezone(zone).replace(tzinfo=None) == instant:
            candidates.add(possible)
    if len(candidates) != 1:
        raise ValueError("nonexistent or ambiguous source wall time")
    return next(iter(candidates)).astimezone(zone)


def _value(name: Field, raw: str, zone: ZoneInfo | None = None):
    if len(raw) > 1000 or not raw or _normalized(raw) in _UNKNOWN:
        raise ValueError("unresolved field")
    if name in _TIMES:
        return _time(raw, zone)
    if name is Field.TIMEZONE:
        return ZoneInfo(raw).key
    if name is Field.LOCATION:
        city, country = (part.strip() for part in raw.rsplit(",", 1))
        if not city or not re.fullmatch(r"[A-Z]{2}", country):
            raise ValueError("city and country code required")
        return Location(city, country)
    if name is Field.BUDGET:
        match = re.fullmatch(r"([A-Z]{3}) (\d{1,12}(?:\.\d{1,3})?)(?:\s*[-–]\s*(\d{1,12}(?:\.\d{1,3})?))?", raw)
        supported = {"AED", "AUD", "BHD", "BRL", "CAD", "CHF", "CNY", "CZK", "DKK", "EUR", "GBP",
                     "HKD", "HUF", "ILS", "INR", "ISK", "JPY", "KRW", "KWD", "MXN", "NOK", "NZD", "PLN",
                     "SAR", "SEK", "SGD", "TND", "TRY", "TWD", "UAH", "USD", "ZAR"}
        if not match or match[1] not in supported:
            raise ValueError("explicit currency code and numeric amount required")
        low, high = Decimal(match[2]), Decimal(match[3] or match[2])
        if low > high:
            raise ValueError("inverted budget")
        return Budget(match[1], low, high)
    if name is Field.DATES:
        days = [_day(item.strip()) for item in raw.split("..")]
        if not 1 <= len(days) <= 2 or days[-1] < days[0]:
            raise ValueError("inverted or invalid date range")
        return DateRange(days[0], days[-1])
    if name is Field.CREW:
        roles = []
        for item in raw.split("|"):
            match = re.fullmatch(r"([a-z][a-z0-9-]{0,40})(?:\s*[x×]\s*([1-9]\d?))?", item.strip().casefold())
            if not match:
                raise ValueError("use explicit role IDs and counts")
            roles.append(RoleRequirement(match[1], int(match[2] or 1)))
        if len(roles) > 16 or len({row.role for row in roles}) != len(roles):
            raise ValueError("repeated or excessive roles")
        return tuple(sorted(roles, key=lambda row: row.role))
    if name in _LISTS:
        items = tuple(sorted({item.strip() for item in raw.split("|") if item.strip()}))
        if not items or len(items) > 24 or any(_normalized(item) in _UNKNOWN for item in items):
            raise ValueError("invalid requirement list")
        if name is Field.ELIGIBLE_COUNTRIES and items != ("any",) and any(
            not re.fullmatch(r"[A-Z]{2}", item) for item in items
        ):
            raise ValueError("invalid applicant country codes")
        if name is Field.ELIGIBLE_APPLICANTS and items != ("any",) and not set(items) <= {"individual", "studio", "collective"}:
            raise ValueError("invalid applicant type")
        if name is Field.ELIGIBLE_SKILLS and any(not re.fullmatch(r"[a-z][a-z0-9-]{0,40}", item) for item in items):
            raise ValueError("invalid skill identifier")
        if name is Field.ELIGIBLE_SKILLS and "none" in items and items != ("none",):
            raise ValueError("ambiguous skill restriction")
        return items
    return raw


def _labeled_lines(body: str):
    for line, text in enumerate(body.splitlines(), 1):
        label, sep, body = text.strip().lstrip("#-* ").partition(":")
        if not sep:
            continue
        label = _normalized(label.strip().replace("_", " "))
        priority = Priority.REQUIRED
        for prefix in ("preferred ", "souhaite "):
            if label.startswith(prefix):
                label, priority = label.removeprefix(prefix), Priority.PREFERRED
                break
        if (name := _ALIASES.get(label)) is not None:
            yield line, name, priority, body.strip()


def _read(documents):
    values, invalid = {}, {}
    sources = []
    for doc in sorted(documents, key=lambda item: (
        item.evidence.evidence_id, item.evidence.source_revision, item.digest,
    )):
        source = Citation(doc.evidence.evidence_id, doc.evidence.source_revision, doc.digest)
        sources.append(source)
        lines = tuple(_labeled_lines(doc.body))
        zones = [(line, raw) for line, name, priority, raw in lines
                 if name is Field.TIMEZONE and priority is Priority.REQUIRED]
        zone = None
        if len({raw for _, raw in zones}) == 1:
            try:
                zone = ZoneInfo(zones[0][1])
            except (ValueError, ZoneInfoNotFoundError):
                pass
        for line, name, priority, raw in lines:
            key = name, priority
            refs = {Citation(source.evidence_id, source.source_revision, source.document_sha256, line)}
            if name in _TIMES:
                refs.update(Citation(source.evidence_id, source.source_revision, source.document_sha256, zone_line)
                            for zone_line, _ in zones)
            try:
                value = _value(name, raw, zone)
            except (ValueError, ZoneInfoNotFoundError):
                invalid.setdefault(key, set()).update(refs)
                continue
            values.setdefault(key, {}).setdefault(value, set()).update(refs)
    return tuple(sorted(set(sources))), values, invalid


def extract(project_id: str, documents: tuple[Document, ...]) -> BriefRevision:
    """Extract explicit statements and cite every resolved assertion and open question."""
    opaque_id(project_id, "project identifier")
    if not isinstance(documents, tuple) or not 1 <= len(documents) <= 16 or any(
        not isinstance(item, Document) for item in documents
    ):
        raise ContractError("brief needs admitted source documents")
    sources, values, invalid = _read(documents)
    facts, questions = {}, {}
    needed = {(name, Priority.REQUIRED) for name in _QUESTIONS}
    for key in sorted(needed | values.keys() | invalid.keys()):
        name, priority = key
        candidates = values.get(key, {})
        citations = tuple(sorted(set().union(*candidates.values(), invalid.get(key, set()))))
        if len(candidates) > 1:
            code = "conflicting_sources"
        elif key in invalid:
            code = "unresolved_value"
        elif not candidates:
            code = "missing"
        else:
            value, refs = next(iter(candidates.items()))
            facts[key] = Fact(name, priority, value, tuple(sorted(refs)))
            continue
        questions[key] = Question(name, priority, code, _QUESTIONS.get(name, f"Can you confirm {name.replace('_', ' ')}?"),
                                  citations or sources)

    zone = facts.get((Field.TIMEZONE, Priority.REQUIRED))
    if zone:
        for name in _TIMES:
            for priority in Priority:
                key = name, priority
                fact = facts.get(key)
                if fact and fact.value.astimezone(ZoneInfo(zone.value)).utcoffset() != fact.value.utcoffset():
                    del facts[key]
                    questions[key] = Question(
                        name, priority, "timezone_conflict", _QUESTIONS.get(name, f"What offset applies to {name.replace('_', ' ')}?"),
                        tuple(sorted(set((*fact.citations, *zone.citations)))),
                    )
    milestones = [facts.get((name, Priority.REQUIRED)) for name in
                  (Field.LOAD_IN, Field.REHEARSAL, Field.SHOW, Field.TEARDOWN)]
    known = [row for row in milestones if row is not None]
    for left, right in zip(known, known[1:]):
        if left.value.astimezone(timezone.utc) > right.value.astimezone(timezone.utc):
            for row in (left, right):
                key = row.field, row.priority
                facts.pop(key, None)
                questions[key] = Question(
                    row.field, row.priority, "schedule_conflict", "What is the correct order and timing of production milestones?",
                    tuple(sorted(set((*left.citations, *right.citations)))),
                )
    deadline_key = (Field.DEADLINE, Priority.REQUIRED)
    deadline = facts.get(deadline_key)
    dates = facts.get((Field.DATES, Priority.REQUIRED))
    if deadline and dates and deadline.value.date() > dates.value.end:
        del facts[deadline_key]
        questions[deadline_key] = Question(
            Field.DEADLINE, Priority.REQUIRED, "deadline_after_project", _QUESTIONS[Field.DEADLINE],
            tuple(sorted(set((*deadline.citations, *dates.citations)))),
        )
    rows = tuple(facts[key] for key in sorted(facts))
    issues = tuple(questions[key] for key in sorted(questions))
    wire = [project_id, [row.to_wire() for row in sources], [row.to_wire() for row in rows],
            [row.to_wire() for row in issues]]
    revision = sha256(json.dumps(wire, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return BriefRevision(project_id, sources, rows, issues, revision)


def diff(previous: BriefRevision, current: BriefRevision) -> dict:
    if previous.project_id != current.project_id:
        raise ContractError("brief changes require the same project")
    before = {(row.field, row.priority): row.value for row in previous.facts}
    after = {(row.field, row.priority): row.value for row in current.facts}
    return {
        "previous_revision": previous.revision, "current_revision": current.revision,
        "changed_fields": sorted({key[0].value for key in before.keys() | after.keys()
                                  if before.get(key) != after.get(key)}),
        "prior_outputs_stale": previous.revision != current.revision,
    }
