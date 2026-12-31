"""Offline lexical and evidence-path retrieval over an authorized catalogue read."""

from __future__ import annotations

from collections import defaultdict, deque
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
import re
import sqlite3
from unicodedata import normalize

from ..contracts import ContractError, EvidenceRef
from ..identity.contracts import label, wire
from ..index import literal_fts_phrase
from ..studios import ProductionView, Role
from . import Access, AuthorityChanged, Catalog, GraphRead, Link
from .contracts import CREATIVE, INSTITUTIONS, VOCABULARY, Key, Kind, Relation
from .semantic import SemanticCandidate, SemanticResult

_FACETS = VOCABULARY | INSTITUTIONS | {Kind.VENUE, Kind.FESTIVAL, Kind.EVENT_EDITION}
_VERIFIED_FACTS = {
    Relation.DEMONSTRATES,
    Relation.VERIFIED_USE,
    Relation.HAS_AESTHETIC,
    Relation.HAS_FORMAT,
    Relation.HELD_AT,
    Relation.PROGRAMMED_AT,
    Relation.HOSTED_BY,
}


class Mode(StrEnum):
    LEXICAL = "lexical"
    HYBRID = "hybrid"


@dataclass(frozen=True, slots=True)
class Query:
    text: str
    kind: Kind = Kind.PERSON
    mode: Mode = Mode.HYBRID
    limit: int = 10
    feature: Key | None = None
    role: Role | None = None
    since: date | None = None
    features: tuple[Key, ...] = ()

    def __post_init__(self):
        label(self.text, "catalogue query", 180)
        if (
            not isinstance(self.kind, Kind)
            or not isinstance(self.mode, Mode)
            or type(self.limit) is not int
            or not 1 <= self.limit <= 20
            or (
                self.feature is not None
                and (not isinstance(self.feature, Key) or self.feature.kind not in _FACETS)
            )
            or (self.role is not None and not isinstance(self.role, Role))
            or (self.since is not None and type(self.since) is not date)
            or not isinstance(self.features, tuple)
            or len(self.features) > 4
            or any(not isinstance(item, Key) or item.kind not in _FACETS for item in self.features)
            or len(set(self.features)) != len(self.features)
            or (self.feature is not None and bool(self.features))
        ):
            raise ContractError("invalid catalogue search filters")
        if self.kind not in CREATIVE and (
            self.feature is not None or self.features or self.role is not None or self.since is not None
        ):
            raise ContractError("experience filters require a creative entity kind")


@dataclass(frozen=True, slots=True)
class EvidencePath:
    feature: Key
    links: tuple[Link, ...]
    evidence: tuple[EvidenceRef, ...]


@dataclass(frozen=True, slots=True)
class Hit:
    key: Key
    label: str
    exact_id: bool
    lexical_label: str | None
    experience: tuple[EvidencePath, ...]
    evidence: tuple[EvidenceRef, ...]
    semantic_model: str | None = None


@dataclass(frozen=True, slots=True)
class SearchResult:
    catalogue_revision: str
    mode: Mode
    eligible_nodes: int
    indexed_labels: int
    hits: tuple[Hit, ...]

    def to_wire(self):
        return {"schema_version": "1", **wire(self)}


@dataclass(frozen=True, slots=True)
class _Label:
    key: Key
    text: str
    evidence: EvidenceRef


def _tokens(text):
    return tuple(re.findall(r"[^\W_]+", normalize("NFKC", text).casefold()))


def _labels(view):
    return (
        *(_Label(key, node.label, node.proof.evidence) for key, node in view.nodes.items()),
        *(_Label(row.key, row.text, row.proof.evidence) for row in view.aliases),
    )


def _lexical(labels, query):
    tokens = _tokens(query.text)
    if not tokens:
        return {}
    # Authorized rows only. Even FTS document frequency and label counts are scoped.
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE VIRTUAL TABLE labels USING fts5(text, tokenize='unicode61 remove_diacritics 2')"
        )
        db.executemany(
            "INSERT INTO labels(rowid,text) VALUES (?,?)",
            (
                (number, " ".join(_tokens(label.text)))
                for number, label in enumerate(labels, start=1)
            ),
        )
        expression = " OR ".join(literal_fts_phrase(token) for token in dict.fromkeys(tokens))
        matches = []
        for rowid, score in db.execute(
            "SELECT rowid, bm25(labels) FROM labels WHERE labels MATCH ?", (expression,)
        ):
            row = labels[rowid - 1]
            if row.key.kind is query.kind:
                matches.append((_tokens(row.text) != tokens, score, row.key, rowid, row))
    best = {}
    for _, _, key, _, row in sorted(matches):
        best.setdefault(key, row)
    return best


def _feature_labels(labels, query):
    required = query.features or ((query.feature,) if query.feature is not None else ())
    if required:
        matches = {}
        for row in labels:
            if row.key in required:
                matches.setdefault(row.key, row)
        return matches if matches.keys() == set(required) else {}
    text = " " + " ".join(_tokens(query.text)) + " "
    matches = {}
    covered_phrases = set()
    features = [(row, " ".join(_tokens(row.text))) for row in labels if row.key.kind in _FACETS]
    for row, phrase in sorted(
        features, key=lambda match: (-len(match[1]), match[0].key, match[0].text)
    ):
        term = f" {phrase} "
        if (
            phrase
            and term in text
            and not any(term in longer and term != longer for longer in covered_phrases)
        ):
            matches.setdefault(row.key, row)
            covered_phrases.add(term)
            if len(matches) > 16:
                raise ContractError(
                    "catalogue query matches too many features; specify a feature ID"
                )
    return matches


def _dedupe_evidence(items):
    return tuple(dict.fromkeys(items))


def _path(view, credit, feature, facts, label_hit):
    links = (credit, *facts)
    evidence = _dedupe_evidence(
        (
            *(link.evidence for link in links),
            label_hit.evidence,
            *(
                view.nodes[key].proof.evidence
                for link in links
                for key in (link.source, link.target)
            ),
        )
    )
    return EvidencePath(feature, links, evidence)


def _paths_for_features(view, features, as_of, since):
    """Match verified production facts or explicit programme and venue links."""
    incoming = defaultdict(list)
    for link in view.links:
        if link.occurred_on is None or link.occurred_on <= as_of.isoformat():
            incoming[link.target].append(link)
    results = defaultdict(dict)

    def remember(source, feature, chain):
        eligible_date = (
            since is not None and chain[0].occurred_on is not None and chain[0].occurred_on >= since
        )
        for require_date in (False, True) if eligible_date else (False,):
            key = feature, require_date
            previous = results[source].get(key)
            if previous is None or len(chain) < len(previous):
                results[source][key] = chain

    for feature in features:
        pending = deque([(feature, ())])
        visited = {feature}
        while pending:
            target, narrowing = pending.popleft()
            for link in incoming[target]:
                if (
                    link.relation == Relation.NARROWER_THAN
                    and len(narrowing) < 3
                    and link.source not in visited
                ):
                    visited.add(link.source)
                    pending.append((link.source, (link, *narrowing)))
                elif link.relation in _VERIFIED_FACTS:
                    remember(link.source, feature, (link, *narrowing))
                    if link.relation in {Relation.HELD_AT, Relation.HOSTED_BY} and link.source.kind is Kind.EVENT_EDITION:
                        for programme in incoming[link.source]:
                            if programme.relation == Relation.PROGRAMMED_AT:
                                remember(programme.source, feature, (programme, link, *narrowing))
                elif link.relation == Relation.EDITION_OF_FESTIVAL:
                    for programme in incoming[link.source]:
                        if programme.relation == Relation.PROGRAMMED_AT:
                            remember(programme.source, feature, (programme, link))
    return results


def _experience(view, query, features, as_of):
    since = query.since.isoformat() if query.since else None
    facts = _paths_for_features(view, features, as_of, since)
    results = defaultdict(dict)
    project_parts = defaultdict(list)
    for part in view.links:
        if part.relation == Relation.PART_OF_PROJECT and part.source.kind in {Kind.INSTALLATION, Kind.EXHIBITION}:
            project_parts[part.target].append(part)
    for link in view.links:
        if link.relation != "credited_on" or link.source.kind is not query.kind:
            continue
        if query.role is not None and link.role != query.role.value:
            continue
        if link.occurred_on and link.occurred_on > as_of.isoformat():
            continue
        if since is not None and link.occurred_on is not None and link.occurred_on < since:
            continue
        needs_fact_date = since is not None and link.occurred_on is None
        chains = list(facts.get(link.target, {}).items())
        if link.source.kind in {Kind.STUDIO, Kind.COLLECTIVE, Kind.TEAM} and link.role == Role.PRODUCTION_STUDIO:
            chains.extend((key, (part, *chain)) for part in project_parts[link.target]
                          for key, chain in facts.get(part.source, {}).items()
                          if chain[0].relation in {Relation.DEMONSTRATES, Relation.VERIFIED_USE,
                                                   Relation.HAS_FORMAT, Relation.HAS_AESTHETIC})
        for (feature, dated), chain in chains:
            if dated != needs_fact_date:
                continue
            if feature.kind in INSTITUTIONS | {Kind.VENUE, Kind.FESTIVAL, Kind.EVENT_EDITION} and not (
                link.occurred_on or chain[0].occurred_on
            ):
                continue
            identity = (feature, link.target, link.role)
            found = results[link.source].get(identity)
            if found is None or len(found.links) > len(chain) + 1:
                results[link.source][identity] = _path(
                    view, link, feature, chain, features[feature]
                )
    return {
        key: tuple(
            sorted(
                paths.values(),
                key=lambda path: (
                    len(path.links),
                    path.feature,
                    path.links[0].target,
                    path.links[0].claim_id,
                ),
            )
        )
        for key, paths in results.items()
    }


def discover(
    catalog: Catalog,
    query: Query,
    access: Access,
    *,
    as_of: date,
    creative: ProductionView | None = None,
    semantic=None,
) -> SearchResult:
    """Discover creative credits and return the evidence for each match."""
    if not isinstance(query, Query):
        raise ContractError("invalid catalogue search request")

    def rank(view):
        if semantic is not None and access.public and query.mode is Mode.HYBRID:
            return _rank(view, query, as_of, semantic, access)
        return _rank(view, query, as_of)

    def unavailable():
        return SearchResult("", query.mode, 0, 0, ())

    result = project_current(catalog, access, as_of, creative, rank, unavailable)
    if any(hit.semantic_model and not all(map(access.evidence, hit.evidence)) for hit in result.hits):
        return project_current(catalog, access, as_of, creative, lambda view: _rank(view, query, as_of), unavailable)
    return result


def project_current(catalog, access, as_of, creative, project, unavailable):
    """Retry a local projection once if its eligible rows change before release."""
    try:
        view = catalog.read(access, as_of=as_of, creative=creative)
        for _ in range(2):
            result = project(view)
            refreshed = catalog.read(access, as_of=as_of, creative=creative)
            if refreshed == view:
                return result
            view = refreshed
    except AuthorityChanged:
        pass
    return unavailable()


def _semantic(view, query, candidates, semantic, access):
    if semantic is None or not candidates:
        return {}, None
    rows = tuple(SemanticCandidate(key, view.nodes[key].label, view.nodes[key].proof.evidence)
                 for key in candidates[:24] if access.evidence(view.nodes[key].proof.evidence))
    try:
        result = semantic(query.text, rows) if rows else None
    except (OSError, ContractError, ValueError):
        return {}, None
    if not isinstance(result, SemanticResult) or not access.evidence(result.model_evidence):
        return {}, None
    allowed = {row.key for row in rows}
    return {key: score for key, score in result.scores if key in allowed}, result


def _rank(view: GraphRead, query: Query, as_of: date, semantic=None, access=None) -> SearchResult:
    labels = _labels(view)
    exact = next(
        (key for key in view.nodes if key.kind is query.kind and key.id == query.text.strip()), None
    )
    required = set(query.features or ((query.feature,) if query.feature is not None else ()))
    filters = bool(required) or query.role is not None or query.since is not None
    indexed_labels = 0

    def response(hits):
        return SearchResult(view.revision, query.mode, len(view.nodes), indexed_labels, tuple(hits))

    if exact is not None and not filters:
        row = view.nodes[exact]
        return response((Hit(exact, row.label, True, None, (), (row.proof.evidence,)),))
    if query.mode is Mode.LEXICAL and filters:
        return response(())

    lexical = _lexical(labels, query)
    indexed_labels = len(labels) if _tokens(query.text) else 0
    lexical_ranks = {key: rank for rank, key in enumerate(lexical)}
    features = (
        _feature_labels(labels, query)
        if query.mode is Mode.HYBRID and query.kind in CREATIVE
        else {}
    )
    if filters and not features:
        return response(())

    experience = _experience(view, query, features, as_of) if features else {}
    if features:
        ordered = sorted(
            (key for key, paths in experience.items() if required <= {path.feature for path in paths}),
            key=lambda key: (-len({path.feature for path in experience[key]}), len(experience[key][0].links),
                             lexical_ranks.get(key, len(lexical)), key),
        )
        candidates = ordered
    else:
        ordered = list(lexical)
        candidates = ordered + [key for key in view.nodes if key.kind is query.kind and key not in lexical]
    if exact is not None:
        ordered = [key for key in ordered if key == exact]
        candidates = ordered
    scores, semantic_result = _semantic(view, query, candidates, semantic, access)
    if scores:
        lexical_rank = {key: index for index, key in enumerate(ordered)}
        semantic_order = sorted(scores, key=lambda key: (-scores[key], key))
        semantic_rank = {key: index for index, key in enumerate(semantic_order)}

        def score(key):
            return sum(1 / (60 + ranks[key]) for ranks in (lexical_rank, semantic_rank) if key in ranks)

        def order(key):
            coverage = len({path.feature for path in experience.get(key, ())})
            exact_label = key in lexical and _tokens(lexical[key].text) == _tokens(query.text)
            return (-coverage, not exact_label, -score(key), key)

        ordered = sorted(dict.fromkeys((*ordered, *semantic_order)), key=order)

    hits = []
    for key in ordered[: query.limit]:
        node = view.nodes[key]
        term = lexical.get(key)
        paths = experience.get(key, ())
        if required:
            first = {feature: next(path for path in paths if path.feature == feature)
                     for feature in sorted(required)}
            paths = tuple(dict.fromkeys((*first.values(), *paths)))
        paths = paths[:5]
        model = semantic_result if key in scores else None
        evidence = _dedupe_evidence(
            (
                node.proof.evidence,
                *((term.evidence,) if term else ()),
                *(ref for path in paths for ref in path.evidence),
                *((model.model_evidence,) if model is not None else ()),
            )
        )
        hits.append(
            Hit(key, node.label, key == exact, term.text if term else None, paths, evidence,
                model.model_digest if model is not None else None)
        )
    return response(hits)
