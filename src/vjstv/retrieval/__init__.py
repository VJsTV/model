"""Rights-aware lexical, semantic and catalogue retrieval over timed clips."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass
from enum import StrEnum
import re
import sqlite3
from unicodedata import normalize

from ..contracts import ContractError, Decision, EvidenceRef, Visibility, opaque_id, require_version
from ..embeddings import Modality, Vector
from ..embeddings.index import (
    Dependency,
    VectorIndex,
    dependencies,
    evidence_key,
    grant_key,
    neighbors,
)
from ..index import literal_fts_phrase
from ..media import MediaState, PlaybackReference, Segment
from ..media_catalog import _wire, parse_record
from ..release_policy import require_digest
from ..rights import RightsAction, RightsUse
from ..timed_media import Access, ModelPin, Source, allowed, public_source


class Field(StrEnum):
    TITLE = "title"
    METADATA = "metadata"
    CAPTION = "caption"
    OBSERVATION = "observation"
    CATALOGUE = "catalogue"


class Mode(StrEnum):
    LEXICAL = "lexical"
    SEMANTIC = "semantic"
    HYBRID = "hybrid"


def _text(value, maximum):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > maximum
        or "\0" in value
        or any(0xD800 <= ord(char) <= 0xDFFF for char in value)
    ):
        raise ContractError("invalid timed search text")


def _contains(parent, item):
    return (
        isinstance(item, Segment)
        and item.state is MediaState.ACTIVE
        and parent.recording_id == item.recording_id
        and parent.start_ms <= item.start_ms < item.end_ms <= parent.end_ms
    )


@dataclass(frozen=True, slots=True)
class Claim:
    field: Field
    span: Segment
    text: str
    evidence: tuple[EvidenceRef, ...]
    facet: str | None = None
    model: ModelPin | None = None

    def __post_init__(self):
        _text(self.text, 1024)
        if (
            not isinstance(self.field, Field)
            or not isinstance(self.span, Segment)
            or not isinstance(self.evidence, tuple)
            or not 1 <= len(self.evidence) <= 4
            or any(not isinstance(ref, EvidenceRef) or not ref.reviewed for ref in self.evidence)
        ):
            raise ContractError("search claims require reviewed timed evidence")
        if self.facet is not None:
            opaque_id(self.facet, "clip facet")
        if self.model is not None and not isinstance(self.model, ModelPin):
            raise ContractError("invalid claim model provenance")


@dataclass(frozen=True, slots=True)
class Seek:
    reference: PlaybackReference
    rights: RightsUse
    recording_start_ms: int
    recording_end_ms: int
    edition_start_ms: int

    def __post_init__(self):
        if (
            not isinstance(self.reference, PlaybackReference)
            or not isinstance(self.rights, RightsUse)
            or self.rights.scope.edition_id != self.reference.edition_id
            or self.rights.scope.action is not RightsAction.VIEW
            or any(
                type(value) is not int or value < 0
                for value in (self.recording_start_ms, self.recording_end_ms, self.edition_start_ms)
            )
            or self.recording_start_ms >= self.recording_end_ms
        ):
            raise ContractError("invalid edition playback mapping")


@dataclass(frozen=True, slots=True)
class Clip:
    id: str
    source: Source
    binding_sha256: str
    claims: tuple[Claim, ...]
    production_kind: str | None = None
    production_id: str | None = None
    seek: Seek | None = None

    def __post_init__(self):
        opaque_id(self.id, "clip ID")
        require_digest(self.binding_sha256)
        if (
            not isinstance(self.source, Source)
            or not isinstance(self.claims, tuple)
            or len(self.claims) > 32
            or any(
                not isinstance(row, Claim) or not _contains(self.source.segment, row.span)
                for row in self.claims
            )
            or any(row.field is Field.CATALOGUE for row in self.claims)
        ):
            raise ContractError("invalid clip claims")
        if (self.production_kind is None) != (self.production_id is None):
            raise ContractError("incomplete catalogue production key")
        if self.production_id is not None:
            opaque_id(self.production_kind, "production kind")
            opaque_id(self.production_id, "production ID")
        if self.seek is not None and (
            not isinstance(self.seek, Seek)
            or self.seek.rights.scope.rendition != self.source.rights.scope.rendition
        ):
            raise ContractError("playback mapping must use the clip rendition")


@dataclass(frozen=True, slots=True)
class Query:
    text: str | None = None
    vectors: tuple[Vector, ...] = ()
    facets: tuple[str, ...] = ()
    intent: Modality | None = None
    limit: int = 10
    mode: Mode = Mode.HYBRID
    approximate_budget: int | None = None
    exclude_id: str | None = None

    def __post_init__(self):
        if self.text is not None:
            _text(self.text, 280)
        if (
            not isinstance(self.mode, Mode)
            or type(self.limit) is not int
            or not 1 <= self.limit <= 20
            or not isinstance(self.vectors, tuple)
            or len(self.vectors) > 4
            or any(not isinstance(item, Vector) for item in self.vectors)
            or not isinstance(self.facets, tuple)
            or len(self.facets) > 8
            or (self.intent is not None and not isinstance(self.intent, Modality))
            or (
                self.approximate_budget is not None
                and (
                    type(self.approximate_budget) is not int
                    or not 20 <= self.approximate_budget <= 5000
                )
            )
        ):
            raise ContractError("invalid multimodal search query")
        if not (self.text or self.vectors or self.facets):
            raise ContractError("timed search needs words, an embedding or facets")
        for value in self.facets:
            opaque_id(value, "requested facet")
        if self.exclude_id is not None:
            opaque_id(self.exclude_id, "excluded clip ID")

    def to_wire(self):
        return {"schema_version": "1", **_wire(asdict(self))}

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict):
            raise ContractError("invalid timed search query fields")
        require_version(raw.get("schema_version"))
        return parse_record(
            cls,
            {key: value for key, value in raw.items() if key != "schema_version"},
            mode=Mode,
            intent=Modality,
            vectors=lambda items: tuple(map(Vector.parse, items))
            if isinstance(items, list)
            else None,
            facets=lambda items: tuple(items) if isinstance(items, list) else None,
        )


@dataclass(frozen=True, slots=True)
class Authority:
    media: Access
    clip_allowed: Callable[[Clip], bool]
    claim_allowed: Callable[[Clip, Claim], bool]
    seek_allowed: Callable[[Clip, Seek], bool]
    public: bool = True

    def __post_init__(self):
        if not isinstance(self.media, Access) or type(self.public) is not bool:
            raise ContractError("invalid clip search authorization")

    def evidence(self, refs, tombstones):
        return all(
            ref.reviewed
            and (not self.public or ref.classification is Visibility.PUBLIC)
            and (Dependency.EVIDENCE, evidence_key(ref)) not in tombstones
            and allowed(self.media.evidence_allowed, ref)
            for ref in refs
        )

    def admits_clip(self, clip, tombstones):
        source = clip.source
        if (
            (self.public and not public_source(source))
            or not self.evidence((source.extraction,), tombstones)
            or (Dependency.ASSET, source.asset_sha256) in tombstones
            or (Dependency.GRANT, grant_key(source)) in tombstones
            or not allowed(self.clip_allowed, clip)
        ):
            return False
        try:
            self.media.require(source, clip.binding_sha256)
        except PermissionError:
            return False
        return True

    def admits_claim(self, clip, claim, tombstones):
        if not (
            isinstance(claim, Claim)
            and _contains(clip.source.segment, claim.span)
            and self.evidence(claim.evidence, tombstones)
            and allowed(self.claim_allowed, clip, claim)
        ):
            return False
        try:
            if claim.field is Field.CAPTION:
                self.media.require(clip.source, clip.binding_sha256, RightsAction.TRANSCRIBE)
            if claim.field is Field.OBSERVATION and (claim.facet or "").startswith(("visual/", "audio/")):
                self.media.require(clip.source, clip.binding_sha256, RightsAction.EDIT)
            if claim.model is not None:
                if (Dependency.MODEL, claim.model.manifest_sha256) in tombstones or (
                    Dependency.EVIDENCE,
                    evidence_key(claim.model.license_review),
                ) in tombstones:
                    return False
                self.media.require_model(claim.model, clip.source)
        except PermissionError:
            return False
        return True


@dataclass(frozen=True, slots=True)
class Reason:
    channel: str
    span: Segment
    evidence: tuple[EvidenceRef, ...]
    score: float
    model_sha256: str | None = None
    scope: str = "timed_clip"


@dataclass(frozen=True, slots=True)
class SeekPoint:
    reference_id: str
    at_ms: int


@dataclass(frozen=True, slots=True)
class Hit:
    clip_id: str
    edition_id: str
    segment: Segment
    label: str | None
    score: float
    reasons: tuple[Reason, ...]
    seek: SeekPoint | None
    matched_span: Segment | None = None


@dataclass(frozen=True, slots=True)
class SearchResult:
    vector_generation: int
    hits: tuple[Hit, ...]

    def to_wire(self):
        return {"schema_version": "1", **_wire(asdict(self))}


def _tokens(text):
    return tuple(re.findall(r"[^\W_]+", normalize("NFKC", text).casefold()))


def _lexical(claims, terms):
    if not terms:
        return {}, {}
    labels = [(key, row) for key, rows in claims.items() for row in rows]
    if not labels:
        return {}, {}
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE VIRTUAL TABLE clip_terms USING fts5(body, tokenize='unicode61 remove_diacritics 2')"
        )
        db.executemany(
            "INSERT INTO clip_terms(rowid,body) VALUES (?,?)",
            ((index, " ".join(_tokens(claim.text))) for index, (_, claim) in enumerate(labels, 1)),
        )
        expression = " OR ".join(literal_fts_phrase(term) for term in dict.fromkeys(terms))
        lexical, graph = {}, {}
        for index, cost in db.execute(
            "SELECT rowid,bm25(clip_terms) AS distance FROM clip_terms WHERE clip_terms MATCH ? ORDER BY distance,rowid",
            (expression,),
        ):
            key, claim = labels[index - 1]
            channel = graph if claim.field is Field.CATALOGUE else lexical
            channel.setdefault(key, (claim, -cost))
    return lexical, graph


def _seek(clip, authority, tombstones, span):
    seek = clip.seek
    if (
        seek is None
        or seek.reference.state is not MediaState.ACTIVE
        or not seek.recording_start_ms <= span.start_ms < seek.recording_end_ms
        or not authority.evidence((seek.reference.evidence,), tombstones)
        or not allowed(authority.seek_allowed, clip, seek)
        or authority.media.rights.decide(seek.rights, authority.media.now()).result
        is not Decision.ALLOW
    ):
        return None
    return SeekPoint(
        seek.reference.reference_id, seek.edition_start_ms + span.start_ms - seek.recording_start_ms
    )


def _collapse(clips, key, selected):
    source = clips[key].source
    span = source.segment
    for other in selected:
        compared = clips[other].source
        if (
            compared.rights.scope.rendition != source.rights.scope.rendition
            or compared.segment.recording_id != span.recording_id
        ):
            continue
        overlap = min(span.end_ms, compared.segment.end_ms) - max(
            span.start_ms, compared.segment.start_ms
        )
        shortest = min(span.end_ms - span.start_ms, compared.duration_ms)
        if overlap * 2 >= shortest:
            return True
    return False


def _fuse(query, clips, claims, artifacts):
    terms = _tokens(query.text or "")
    ranks = defaultdict(float)
    reasons = defaultdict(dict)
    vectors_used = defaultdict(list)

    def add(key, channel, rank, span, evidence, raw, weight=1.0, model=None, scope="timed_clip"):
        if channel not in reasons[key]:
            ranks[key] += weight / (60 + rank)
            reasons[key][channel] = Reason(channel, span, evidence, round(raw, 8), model, scope)

    lexical, graph = _lexical(claims, terms) if query.mode is not Mode.SEMANTIC else ({}, {})
    for lane, matches in (("lexical", lexical), ("catalogue", graph)):
        for rank, (key, (claim, raw)) in enumerate(matches.items(), 1):
            scope = "production_context" if lane == "catalogue" else "timed_clip"
            add(key, lane, rank, claim.span, claim.evidence, raw, scope=scope)

    by_source = defaultdict(list)
    for key, clip in clips.items():
        by_source[clip.source].append(key)
    by_modality = defaultdict(list)
    for artifact in artifacts:
        if artifact.source in by_source:
            by_modality[artifact.vector.modality].append(artifact)
    if query.mode is not Mode.LEXICAL:
        for modality, rows in sorted(by_modality.items()):
            best = {}
            for vector in query.vectors:
                # Model-space lists rank independently. Never compare raw cosine across models.
                hits = neighbors(
                    vector,
                    tuple(rows),
                    limit=20,
                    candidate_budget=query.approximate_budget,
                    group_sources=True,
                )
                distinct = set()
                for hit in hits:
                    if hit.cosine <= 0:
                        continue
                    item = hit.artifact
                    for key in by_source[item.source]:
                        rank = len(distinct) + 1
                        if key in distinct:
                            continue
                        distinct.add(key)
                        previous = best.get(key)
                        if previous is None or rank < previous[0]:
                            best[key] = rank, hit
            for key, (rank, hit) in sorted(best.items()):
                item = hit.artifact
                add(
                    key,
                    modality.value,
                    rank,
                    item.source.segment,
                    (item.source.extraction,),
                    hit.cosine,
                    2 if query.intent is modality else 1,
                    item.vector.space.pin.manifest_sha256,
                )
                vectors_used[key].append(item)
    if query.facets:
        requested = set(query.facets)
        for key, rows in claims.items():
            matching = [row for row in rows if row.facet in requested]
            if matching:
                claim = matching[0]
                scope = "production_context" if claim.field is Field.CATALOGUE else "timed_clip"
                add(
                    key,
                    "facet",
                    1,
                    claim.span,
                    claim.evidence,
                    len({row.facet for row in matching}) / len(requested),
                    scope=scope,
                )
    if query.text in clips:
        clip = clips[query.text]
        add(clip.id, "exact", 1, clip.source.segment, (clip.source.extraction,), 1, 200)
    return ranks, reasons, vectors_used


def search(
    index: VectorIndex,
    catalogue: tuple[Clip, ...],
    query: Query,
    authority: Authority,
    *,
    catalogue_claims: Callable[[Clip], tuple[Claim, ...]] | None = None,
) -> SearchResult:
    if (
        not isinstance(query, Query)
        or not isinstance(catalogue, tuple)
        or len(catalogue) > 5000
        or any(not isinstance(clip, Clip) for clip in catalogue)
        or len({clip.id for clip in catalogue}) != len(catalogue)
    ):
        raise ContractError("invalid clip search collection")
    snapshot = (
        index.eligible(authority.media, public=authority.public)
        if query.mode is not Mode.LEXICAL and query.vectors
        else index.guard()
    )

    def assemble(clip):
        extra = catalogue_claims(clip) if catalogue_claims is not None else ()
        if (
            not isinstance(extra, tuple)
            or len(extra) > 32
            or any(
                not isinstance(claim, Claim) or claim.field is not Field.CATALOGUE
                for claim in extra
            )
        ):
            raise ContractError("invalid reviewed catalogue projection")
        return tuple(
            row
            for row in (*clip.claims, *extra)
            if authority.admits_claim(clip, row, snapshot.tombstones)
        )

    clips, claims = {}, {}
    for clip in sorted(catalogue, key=lambda row: row.id):
        if clip.id != query.exclude_id and authority.admits_clip(clip, snapshot.tombstones):
            accepted = assemble(clip)
            if set(query.facets) <= {row.facet for row in accepted}:
                clips[clip.id], claims[clip.id] = clip, accepted

    ranks, reasons, used = _fuse(query, clips, claims, snapshot.records)
    terms = set(_tokens(query.text or ""))

    def local_rerank(key):
        coverage = (
            max(
                (len(terms & set(_tokens(row.text))) / len(terms) for row in claims[key]), default=0
            )
            if terms
            else 0
        )
        return ranks[key] + 0.006 * coverage if query.mode is Mode.HYBRID else ranks[key]

    shortlist = sorted(ranks, key=lambda key: (-ranks[key], key))[:60]
    chosen = []
    for key in sorted(shortlist, key=lambda key: (-local_rerank(key), key)):
        if not _collapse(clips, key, chosen):
            chosen.append(key)
        if len(chosen) == query.limit:
            break

    results = []
    for key in chosen:
        clip = clips[key]
        if not authority.admits_clip(clip, snapshot.tombstones) or assemble(clip) != claims[key]:
            raise PermissionError("clip evidence changed during ranking")
        for item in used[key]:
            if dependencies(item) & snapshot.tombstones:
                raise PermissionError("vector evidence has been withdrawn")
            authority.media.require(item.source, item.input_sha256, RightsAction.EDIT)
            authority.media.require_model(item.vector.space.pin, item.source)
        title = next((row.text for row in claims[key] if row.field is Field.TITLE), None)
        evidence_reasons = tuple(reasons[key].values())
        timed = [reason for reason in evidence_reasons if reason.scope == "timed_clip"]
        matched = min(timed, key=lambda reason: (reason.span.end_ms - reason.span.start_ms,
                                                 -reason.score, reason.span.start_ms), default=None)
        span = matched.span if matched is not None else clip.source.segment
        results.append(
            Hit(
                key,
                clip.source.rights.scope.edition_id,
                clip.source.segment,
                title,
                round(local_rerank(key), 8),
                evidence_reasons,
                _seek(clip, authority, snapshot.tombstones, span),
                matched.span if matched is not None else None,
            )
        )
    if not index.current(snapshot):
        raise PermissionError("search evidence changed during ranking")
    return SearchResult(snapshot.generation, tuple(results))


def similar_to(index, catalogue, clip_id, authority, *, intent=None, limit=10):
    """Use only the current, admitted vectors of the named clip as similarity queries."""
    snapshot = index.eligible(authority.media, public=authority.public)
    clip = next((row for row in catalogue if row.id == clip_id), None)
    if clip is None or not authority.admits_clip(clip, snapshot.tombstones):
        return SearchResult(snapshot.generation, ())
    per_space = {}
    for row in snapshot.records:
        if row.source == clip.source and (intent is None or row.vector.modality is intent):
            per_space.setdefault(row.vector.space.fingerprint, row)
    if not per_space:
        return SearchResult(snapshot.generation, ())
    selected = tuple(per_space.values())[:4]
    query = Query(
        vectors=tuple(row.vector for row in selected),
        limit=limit,
        mode=Mode.SEMANTIC,
        intent=intent,
        exclude_id=clip_id,
    )
    result = search(index, catalogue, query, authority)
    for seed in selected:
        authority.media.require(seed.source, seed.input_sha256)
        authority.media.require_model(seed.vector.space.pin, seed.source)
    if not index.current(snapshot) or not authority.admits_clip(clip, snapshot.tombstones):
        raise PermissionError("similarity source changed during ranking")
    return result
