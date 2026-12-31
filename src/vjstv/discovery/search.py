"""Permission-filtered asset discovery with cited rank signals."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
import math
import re
from unicodedata import normalize

from ..contracts import ContractError, EvidenceRef
from ..rights import require_instant
from .assets import Asset, Catalogue, Kind, _version, ids, text


def _terms(value: str) -> frozenset[str]:
    return frozenset(re.findall(r"[^\W_]+", normalize("NFKC", value).casefold()))


class _EvidenceChanged(PermissionError):
    """The search must be recomputed against fresh authority."""


@dataclass(frozen=True, slots=True)
class Query:
    territory: str
    phrase: str = ""
    asset_id: str | None = None
    creator_id: str | None = None
    pack_slug: str | None = None
    kind: Kind | None = None
    format: str | None = None
    theme: str | None = None
    application: tuple[str, tuple[int, int, int]] | None = None
    alpha: bool | None = None
    related_to: str | None = None
    limit: int = 10
    hybrid: bool = True

    def __post_init__(self):
        if not isinstance(self.phrase, str) or self.phrase:
            text(self.phrase, 200)
        for value in (self.asset_id, self.creator_id, self.pack_slug, self.format, self.related_to):
            if value is not None:
                ids(value)
        if self.theme is not None:
            text(self.theme, 80)
        if self.application is not None:
            if not isinstance(self.application, tuple) or len(self.application) != 2:
                raise ContractError("compatibility query requires application and version")
            ids(self.application[0])
            _version(self.application[1])
        if (
            self.kind is not None and not isinstance(self.kind, Kind)
            or self.alpha is not None and type(self.alpha) is not bool
            or type(self.limit) is not int or not 1 <= self.limit <= 20
            or type(self.hybrid) is not bool
        ):
            raise ContractError("invalid discovery query")


@dataclass(frozen=True, slots=True)
class Relation:
    asset_id: str
    asset_revision: str
    kind: str
    target_id: str
    label: str
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        ids(self.asset_id, self.asset_revision, self.target_id)
        text(self.label, 160)
        if self.kind not in {"project", "artist", "technique"}:
            raise ContractError("unknown discovery relationship")
        _refs(self.evidence)


def _refs(refs):
    if (
        not isinstance(refs, tuple) or not refs or len(refs) > 16
        or any(not isinstance(ref, EvidenceRef) for ref in refs)
    ):
        raise ContractError("discovery signals need evidence")


@dataclass(frozen=True, slots=True)
class SemanticMatch:
    asset_id: str
    asset_revision: str
    score: float
    evidence: tuple[EvidenceRef, ...]
    clip_id: str | None = None
    timed_ms: tuple[int, int] | None = None

    def __post_init__(self):
        ids(self.asset_id, self.asset_revision)
        if type(self.score) not in {float, int} or not math.isfinite(self.score) or self.score <= 0:
            raise ContractError("invalid semantic rank")
        _refs(self.evidence)
        if self.clip_id is not None:
            ids(self.clip_id)
        if self.timed_ms is not None and (
            self.clip_id is None or not isinstance(self.timed_ms, tuple) or len(self.timed_ms) != 2
            or any(type(value) is not int for value in self.timed_ms)
            or not 0 <= self.timed_ms[0] < self.timed_ms[1]
        ):
            raise ContractError("invalid clip explanation span")


@dataclass(frozen=True, slots=True)
class Promotion:
    asset_id: str
    asset_revision: str
    starts_at: datetime
    expires_at: datetime
    evidence: EvidenceRef

    def __post_init__(self):
        ids(self.asset_id, self.asset_revision)
        require_instant(self.starts_at)
        require_instant(self.expires_at)
        if self.starts_at >= self.expires_at or not isinstance(self.evidence, EvidenceRef):
            raise ContractError("invalid promotion window")


def _citations(refs):
    return [{"evidence_id": key, "source_revision": revision}
            for key, revision in sorted({(ref.evidence_id, ref.source_revision) for ref in refs})]


def _reason(code, refs, **details):
    return {"code": code, "citations": _citations(refs), **details}


def _facet_match(query: Query, pack: str, asset: Asset, relations) -> bool:
    tech = asset.technical
    themes = {value.casefold() for value in asset.themes}
    themes.update(item.target_id.casefold() for item in relations if item.kind == "technique")
    return (
        (query.asset_id is None or query.asset_id == asset.asset_id)
        and (query.creator_id is None or query.creator_id == asset.creator_id)
        and (query.pack_slug is None or query.pack_slug == pack)
        and (query.kind is None or query.kind is asset.kind)
        and (query.format is None or query.format == tech.format)
        and (query.theme is None or query.theme.casefold() in themes)
        and (query.alpha is None or query.alpha is tech.alpha)
        and (query.application is None or any(rule.supports(*query.application) for rule in tech.compatibility))
    )


class Discovery:
    def __init__(
        self, catalogue: Catalogue, *, clock: Callable[[], datetime],
        graph: Callable[[tuple[Asset, ...]], Iterable[Relation]] | None = None,
        semantic: Callable[[Query, tuple[Asset, ...]], Iterable[SemanticMatch]] | None = None,
        concepts: tuple[tuple[str, ...], ...] = (),
        promotions: Callable[[], Iterable[Promotion]] | None = None,
    ):
        self.catalogue = catalogue
        self.clock = clock
        self.graph = graph
        self.semantic = semantic
        self.concepts = tuple(tuple(_terms(label) for label in group) for group in concepts)
        self.promotions = promotions

    def _relations(self, allowed):
        matched = defaultdict(list)
        if self.graph:
            for row in self.graph(tuple(asset for _, asset in allowed.values())):
                if not isinstance(row, Relation):
                    raise ContractError("graph projection must supply typed relation evidence")
                key = (row.asset_id, row.asset_revision)
                if key in allowed and all(map(self.catalogue.evidence_current, row.evidence)):
                    matched[key].append(row)
        return {
            key: tuple(sorted(set(rows), key=lambda row: (
                row.kind, row.target_id, row.label,
                tuple((ref.evidence_id, ref.source_revision) for ref in row.evidence),
            )))
            for key, rows in matched.items()
        }

    def _semantic(self, query, candidates):
        scores = {}
        if self.semantic and query.hybrid and _terms(query.phrase):
            for hit in self.semantic(query, tuple(asset for _, asset in candidates.values())):
                if not isinstance(hit, SemanticMatch):
                    raise ContractError("semantic projection must supply typed match evidence")
                key = (hit.asset_id, hit.asset_revision)
                if key not in candidates or not all(map(self.catalogue.evidence_current, hit.evidence)):
                    continue
                previous = scores.get(key)
                if previous is None or hit.score > previous.score:
                    scores[key] = hit
        return scores

    def _rank(self, query, key, asset, relations, seed, semantic, best_semantic, concepts):
        terms = _terms(query.phrase)
        title = _terms(asset.title)
        words = _terms(" ".join((asset.title, asset.description, asset.kind, *asset.themes)))
        score = 0.0
        reasons = []
        refs = {asset.evidence}
        if query.phrase.strip() == asset.asset_id or query.asset_id == asset.asset_id:
            score += 100
            reasons.append(_reason("exact_id", refs))
        if terms & words:
            score += (2 * len(terms & title) + len(terms & words)) / len(terms)
            reasons.append(_reason("lexical_match", refs, terms=sorted(terms & words)))
        graph_matches = [row for row in relations if terms & _terms(row.label)]
        if graph_matches and query.hybrid:
            graph_refs = {ref for row in graph_matches for ref in row.evidence}
            refs.update(graph_refs)
            score += 1
            reasons.append(_reason("catalogue_relationship", graph_refs))
        concept_matches = sum(any(alias and alias <= words for alias in group) for group in concepts)
        if concept_matches:
            score += 0.75
            reasons.append(_reason("controlled_vocabulary_match", (asset.evidence,)))
        if hit := semantic.get(key):
            score += hit.score / best_semantic
            refs.update(hit.evidence)
            span = list(hit.timed_ms) if hit.timed_ms is not None else None
            reasons.append(_reason("multimodal_match", hit.evidence, clip_id=hit.clip_id, timed_ms=span))
        if seed:
            if terms and not reasons:
                return score, [], refs
            _, origin, origin_links = seed
            shared = bool(set(origin.themes) & set(asset.themes)) or origin.creator_id == asset.creator_id
            origin_by_key = {(row.kind, row.target_id): row for row in origin_links}
            common = [row for row in relations if (row.kind, row.target_id) in origin_by_key]
            if shared or common:
                source = {asset.evidence, origin.evidence}
                for row in common:
                    source.update(row.evidence)
                    source.update(origin_by_key[row.kind, row.target_id].evidence)
                refs.update(source)
                score += 1
                reasons.append(_reason("related_catalogue_record", source))
            else:
                return score, [], refs
        if not reasons and not terms and not query.related_to:
            reasons.append(_reason("catalogue_browse", (asset.evidence,)))
        return score, reasons, refs

    @staticmethod
    def _organic(ranked, limit):
        ordered = sorted(ranked, key=lambda row: (-row[0], row[2].asset_id))
        chosen, content, creators = [], set(), Counter()
        for diversity_pass in (True, False):
            for row in ordered:
                _, _, asset, _, _ = row
                identity = asset.download.digest
                if identity in content or (diversity_pass and creators[asset.creator_id]):
                    continue
                chosen.append(row)
                content.add(identity)
                creators[asset.creator_id] += 1
                if len(chosen) == limit:
                    return chosen
        return chosen

    @staticmethod
    def _hit(row, links):
        score, slug, asset, reasons, _ = row
        return {
            "asset": asset.metadata(), "pack_slug": slug, "score": round(score, 6), "reasons": reasons,
            "related": [
                {"kind": link.kind, "target_id": link.target_id, "label": link.label,
                 "citations": _citations(link.evidence)} for link in links
            ],
        }

    def _search(self, query):
        allowed = {(asset.asset_id, asset.revision): (slug, asset)
                   for slug, asset in self.catalogue.visible(query.territory)}
        ids = {asset.asset_id: key for key, (_, asset) in allowed.items()}
        if query.related_to is not None and query.related_to not in ids:
            return {"schema_version": "1", "organic": [], "promoted": []}
        related_key = ids.get(query.related_to)
        exact = query.asset_id or (query.phrase.strip() if query.phrase.strip() in ids else None)
        links = self._relations(allowed)
        implicated = {ref for rows in links.values() for row in rows for ref in row.evidence}
        seed = (*allowed[related_key], links.get(related_key, ())) if related_key else None
        candidates = {
            key: (slug, asset) for key, (slug, asset) in allowed.items()
            if key != related_key and (seed is None or asset.download.digest != seed[1].download.digest)
            and (exact is None or asset.asset_id == exact) and _facet_match(query, slug, asset, links.get(key, ()))
        }
        semantic = self._semantic(query, candidates) if exact is None else {}
        terms = _terms(query.phrase)
        concepts = [
            group for group in self.concepts if any(alias and alias <= terms for alias in group)
        ] if query.hybrid else []
        ranked = []
        best_semantic = max((item.score for item in semantic.values()), default=1)
        for key, (slug, asset) in candidates.items():
            score, reasons, refs = self._rank(
                query, key, asset, links.get(key, ()), seed, semantic, best_semantic, concepts,
            )
            if reasons:
                ranked.append((score, slug, asset, reasons, refs))
                implicated.update(refs)
        organic = self._organic(ranked, query.limit)
        promoted = []
        selected = {row[2].download.digest for row in organic}
        eligible_placements = {}
        now = self.clock()
        if self.promotions and exact is None and query.related_to is None:
            for placement in self.promotions():
                key = (placement.asset_id, placement.asset_revision)
                if (
                    key in candidates and placement.starts_at <= now < placement.expires_at
                    and self.catalogue.evidence_current(placement.evidence)
                ):
                    eligible_placements.setdefault(key, placement)
        for row in sorted(ranked, key=lambda item: (-item[0], item[2].asset_id)):
            asset = row[2]
            key = asset.asset_id, asset.revision
            if (placement := eligible_placements.get(key)) is not None and asset.download.digest not in selected:
                promoted.append({
                    **self._hit(row, links.get(key, ())), "disclosure": "Promoted",
                    "placement_citations": _citations((placement.evidence,)),
                })
                selected.add(asset.download.digest)
                implicated.add(placement.evidence)
                if len(promoted) == 2:
                    break
        if allowed != {(asset.asset_id, asset.revision): (slug, asset)
                       for slug, asset in self.catalogue.visible(query.territory)}:
            raise _EvidenceChanged()
        if any(not self.catalogue.evidence_current(ref) for ref in implicated):
            raise _EvidenceChanged()
        if any(not (placement.starts_at <= self.clock() < placement.expires_at)
               for placement in eligible_placements.values()):
            raise _EvidenceChanged()
        return {
            "schema_version": "1",
            "organic": [self._hit(row, links.get((row[2].asset_id, row[2].revision), ())) for row in organic],
            "promoted": promoted,
        }

    def search(self, query: Query) -> dict:
        if not isinstance(query, Query):
            raise ContractError("invalid discovery query")
        try:
            return self._search(query)
        except PermissionError:
            try:
                return self._search(query)
            except PermissionError:
                return {"schema_version": "1", "organic": [], "promoted": []}
