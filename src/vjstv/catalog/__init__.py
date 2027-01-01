"""Read-only, evidence-filtered projections of the local audiovisual graph."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import sqlite3
from types import MappingProxyType

from ..contracts import ContractError, EvidenceRef, Visibility
from ..identity.contracts import ClaimState, name_key, wire
from ..studios import AffiliationEdge, ContextKind, CreditEdge, ProductionView
from .contracts import CREATIVE, Alias, Edge, Key, Kind, Node, Relation, Snapshot, Specification


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    record: str


@dataclass(frozen=True, slots=True)
class Coverage:
    nodes: int
    aliases: int
    links: int


@dataclass(frozen=True, slots=True)
class ImportReceipt:
    generation: int
    revision: str
    digest: str
    changed: bool
    stored: Coverage


class AuthorityChanged(ContractError):
    """The creative projection lost its current authorization during a read."""


class InvalidSnapshot(ContractError):
    def __init__(self, diagnostics: tuple[Diagnostic, ...]):
        super().__init__("invalid staged catalogue snapshot")
        self.diagnostics = diagnostics


def _duplicates(values):
    return {value for value, count in Counter(values).items() if count > 1}


def _has_cycle(edges):
    connections = defaultdict(list)
    degrees = Counter()
    for edge in edges:
        connections[edge.source].append(edge.target)
        degrees[edge.source] += 0
        degrees[edge.target] += 1
    pending = deque(key for key, degree in degrees.items() if not degree)
    visited = 0
    while pending:
        source = pending.popleft()
        visited += 1
        for target in connections[source]:
            degrees[target] -= 1
            if not degrees[target]:
                pending.append(target)
    return visited != len(degrees)


def audit(snapshot: Snapshot) -> tuple[Diagnostic, ...]:
    """Trusted import diagnostics. Never call this on behalf of a discovery query."""
    records = (*snapshot.nodes, *snapshot.aliases, *snapshot.edges)
    errors = [
        Diagnostic("duplicate_claim", item)
        for item in _duplicates(row.proof.claim_id for row in records)
    ]
    evidence = {}
    keys = {row.key for row in snapshot.nodes}
    for key in _duplicates(row.key for row in snapshot.nodes):
        errors.append(Diagnostic("duplicate_entity", f"{key.kind}/{key.id}"))
    for row in records:
        ref = row.proof.evidence
        key = ref.evidence_id, ref.source_revision
        if evidence.setdefault(key, ref) != ref:
            errors.append(Diagnostic("conflicting_evidence", row.proof.claim_id))
        if row.proof.state is ClaimState.PENDING:
            errors.append(Diagnostic("unreviewed_claim", row.proof.claim_id))
    for row in snapshot.aliases:
        if row.key not in keys:
            errors.append(Diagnostic("dangling_alias", row.proof.claim_id))
    hierarchies = defaultdict(list)
    for row in snapshot.edges:
        if row.source not in keys or row.target not in keys:
            errors.append(Diagnostic("dangling_edge", row.proof.claim_id))
        if row.proof.state is ClaimState.VERIFIED and row.relation in (
            Relation.NARROWER_THAN,
            Relation.PART_OF_PROJECT,
            Relation.LOCATED_IN,
        ):
            hierarchies[row.relation].append(row)
    for relation, links in hierarchies.items():
        if _has_cycle(links):
            errors.append(Diagnostic("hierarchy_cycle", relation.value))
    return tuple(sorted(set(errors), key=lambda issue: (issue.code, issue.record)))


@dataclass(frozen=True, slots=True)
class Access:
    node_allowed: Callable[[Node], bool]
    alias_allowed: Callable[[Alias], bool]
    edge_allowed: Callable[[Edge], bool]
    evidence_allowed: Callable[[EvidenceRef], bool]
    creative_allowed: Callable[[CreditEdge | AffiliationEdge], bool]
    restriction_allowed: Callable[[Edge | Alias], bool] = lambda _: False
    public: bool = True

    def __post_init__(self):
        callbacks = (
            self.node_allowed,
            self.alias_allowed,
            self.edge_allowed,
            self.evidence_allowed,
            self.creative_allowed,
            self.restriction_allowed,
        )
        if type(self.public) is not bool or not all(callable(callback) for callback in callbacks):
            raise ContractError("invalid catalogue access policy")

    def evidence(self, ref):
        return (
            ref.reviewed
            and (not self.public or ref.classification is Visibility.PUBLIC)
            and _allows(self.evidence_allowed, ref)
        )

    def admits(self, row, gate, day):
        return (
            row.period.includes(day)
            and row.proof.state is ClaimState.VERIFIED
            and (not self.public or row.visibility is Visibility.PUBLIC)
            and self.evidence(row.proof.evidence)
            and _allows(gate, row)
        )


def _allows(check, row, *, error_result=False):
    try:
        return check(row) is True
    except Exception:
        return error_result


@dataclass(frozen=True, slots=True)
class Link:
    source: Key
    relation: str
    target: Key
    claim_id: str
    evidence: EvidenceRef
    occurred_on: str | None = None
    version: str | None = None
    specification: Specification | None = None
    role: str | None = None
    source_identity_id: str | None = None


@dataclass(frozen=True, slots=True)
class GraphRead:
    """An authorized result at one point in time. Obtain a fresh read per request."""

    revision: str
    nodes: Mapping[Key, Node]
    aliases: tuple[Alias, ...]
    links: tuple[Link, ...]

    @property
    def coverage(self):
        return Coverage(len(self.nodes), len(self.aliases), len(self.links))

    def paths(self, start: Key, end: Key, *, max_hops: int = 6, limit: int = 10):
        """Return bounded, deterministic shortest-first paths, including edge citations."""
        if (
            type(max_hops) is not int
            or not 1 <= max_hops <= 6
            or type(limit) is not int
            or not 1 <= limit <= 20
        ):
            raise ContractError("invalid catalogue traversal bounds")
        if start not in self.nodes or end not in self.nodes or start == end:
            return ()
        adjacency = defaultdict(list)
        for link in self.links:
            adjacency[link.source].append((link.target, link))
            adjacency[link.target].append((link.source, link))
        queue = deque([(start, frozenset({start}), ())])
        result = []
        # Bound work as well as result count for densely connected catalogues.
        examined = 0
        while queue and len(result) < limit and examined < 20_000:
            key, visited, chain = queue.popleft()
            if key == end:
                result.append(chain)
                continue
            if len(chain) == max_hops:
                continue
            for neighbor, link in adjacency[key]:
                examined += 1
                if examined > 20_000:
                    break
                if neighbor not in visited:
                    queue.append((neighbor, visited | {neighbor}, (*chain, link)))
        return tuple(result)


_SQL = """
CREATE TABLE IF NOT EXISTS catalogue_revision (
    generation INTEGER PRIMARY KEY,
    revision TEXT NOT NULL UNIQUE,
    digest TEXT NOT NULL,
    identity_digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalogue_evidence (
    id TEXT NOT NULL, revision TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY (id, revision)
);
CREATE TABLE IF NOT EXISTS catalogue_node (
    kind TEXT NOT NULL, id TEXT NOT NULL, evidence_id TEXT NOT NULL,
    evidence_revision TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY (kind, id),
    FOREIGN KEY (evidence_id, evidence_revision) REFERENCES catalogue_evidence
);
CREATE TABLE IF NOT EXISTS catalogue_alias (
    claim_id TEXT PRIMARY KEY, kind TEXT NOT NULL, id TEXT NOT NULL,
    evidence_id TEXT NOT NULL, evidence_revision TEXT NOT NULL, payload TEXT NOT NULL,
    FOREIGN KEY (kind, id) REFERENCES catalogue_node,
    FOREIGN KEY (evidence_id, evidence_revision) REFERENCES catalogue_evidence
);
CREATE TABLE IF NOT EXISTS catalogue_edge (
    claim_id TEXT PRIMARY KEY, source_kind TEXT NOT NULL, source_id TEXT NOT NULL,
    target_kind TEXT NOT NULL, target_id TEXT NOT NULL, evidence_id TEXT NOT NULL,
    evidence_revision TEXT NOT NULL, payload TEXT NOT NULL,
    FOREIGN KEY (source_kind, source_id) REFERENCES catalogue_node,
    FOREIGN KEY (target_kind, target_id) REFERENCES catalogue_node,
    FOREIGN KEY (evidence_id, evidence_revision) REFERENCES catalogue_evidence
);
"""


class Catalog:
    """One local SQLite database per authorization domain."""

    def __init__(self, path: str | Path = ":memory:"):
        self._db = sqlite3.connect(path)
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(_SQL)

    def close(self):
        self._db.close()

    def _revision(self):
        return self._db.execute(
            "SELECT generation,revision,digest,identity_digest FROM catalogue_revision ORDER BY generation DESC LIMIT 1"
        ).fetchone()

    def replace(
        self,
        snapshot: Snapshot,
        *,
        expected_generation: int,
        store_allowed: Callable[[EvidenceRef], bool],
    ) -> ImportReceipt:
        """Stage a reviewed manifest and atomically replace the active revision."""
        if (
            not isinstance(snapshot, Snapshot)
            or type(expected_generation) is not int
            or expected_generation < 0
        ):
            raise ContractError("invalid catalogue replacement")
        errors = audit(snapshot)
        if errors:
            raise InvalidSnapshot(errors)
        records = (*snapshot.nodes, *snapshot.aliases, *snapshot.edges)
        refs = {row.proof.evidence for row in records}
        if not all(ref.reviewed and _allows(store_allowed, ref) for ref in refs):
            raise PermissionError("catalogue storage authorization required")
        digest = snapshot.digest
        coverage = Coverage(len(snapshot.nodes), len(snapshot.aliases), len(snapshot.edges))
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            current = self._revision()
            generation = current[0] if current else 0
            if current and current[1:3] == (snapshot.revision, digest):
                return ImportReceipt(generation, snapshot.revision, digest, False, coverage)
            if generation != expected_generation:
                raise ContractError("stale catalogue generation")
            if self._db.execute(
                "SELECT 1 FROM catalogue_revision WHERE revision=?", (snapshot.revision,)
            ).fetchone():
                raise ContractError("catalogue revision has already been used")
            for table in (
                "catalogue_edge",
                "catalogue_alias",
                "catalogue_node",
                "catalogue_evidence",
            ):
                self._db.execute(f"DELETE FROM {table}")
            self._db.executemany(
                "INSERT INTO catalogue_evidence VALUES (?,?,?)",
                ((ref.evidence_id, ref.source_revision, json.dumps(wire(ref))) for ref in refs),
            )
            self._db.executemany(
                "INSERT INTO catalogue_node VALUES (?,?,?,?,?)",
                ((*_key_fields(row.key), *_record_fields(row)) for row in snapshot.nodes),
            )
            self._db.executemany(
                "INSERT INTO catalogue_alias VALUES (?,?,?,?,?,?)",
                (
                    (row.proof.claim_id, *_key_fields(row.key), *_record_fields(row))
                    for row in snapshot.aliases
                ),
            )
            self._db.executemany(
                "INSERT INTO catalogue_edge VALUES (?,?,?,?,?,?,?,?)",
                (
                    (
                        row.proof.claim_id,
                        *_key_fields(row.source),
                        *_key_fields(row.target),
                        *_record_fields(row),
                    )
                    for row in snapshot.edges
                ),
            )
            generation += 1
            self._db.execute(
                "INSERT INTO catalogue_revision VALUES (?,?,?,?)",
                (generation, snapshot.revision, digest, snapshot.identity_snapshot_digest),
            )
        return ImportReceipt(generation, snapshot.revision, digest, True, coverage)

    def _records(self, table, parser):
        statement = f"""SELECT row.payload, evidence.payload FROM {table} AS row
            JOIN catalogue_evidence AS evidence
                ON row.evidence_id=evidence.id AND row.evidence_revision=evidence.revision"""
        for payload, evidence in self._db.execute(statement):
            row = json.loads(payload)
            row["proof"]["evidence"] = json.loads(evidence)
            yield parser(row)

    def read(
        self, access: Access, *, as_of: date, creative: ProductionView | None = None
    ) -> GraphRead:
        if type(as_of) is not date or not isinstance(access, Access):
            raise ContractError("catalogue read requires scope and date")
        # Use a single database snapshot across the node, alias, and edge tables.
        with self._db:
            self._db.execute("BEGIN")
            revision = self._revision()
            if revision is None:
                return GraphRead("", MappingProxyType({}), (), ())
            if creative is not None and (
                not isinstance(creative, ProductionView)
                or creative.index.snapshot_digest != revision[3]
                or creative.identity.as_of != as_of
                or (access.public and not creative.identity.access.public)
            ):
                raise ContractError(
                    "catalogue and creative views must share identity revision, date, and scope"
                )
            projection = _Projection(access, as_of, creative)
            result = projection.read(
                revision[1],
                self._records("catalogue_node", Node.parse),
                self._records("catalogue_alias", Alias.parse),
                self._records("catalogue_edge", Edge.parse),
            )
        if creative is not None and not creative.identity.current():
            raise AuthorityChanged("creative authorization changed during catalogue read")
        return result


def _key_fields(key):
    return key.kind.value, key.id


def _record_fields(row):
    body = wire(row)
    ref = row.proof.evidence
    del body["proof"]["evidence"]
    return ref.evidence_id, ref.source_revision, json.dumps(body)


_CREATIVE_TARGETS = {
    Kind.WORK: ContextKind.WORK,
    Kind.PROJECT: ContextKind.PROJECT,
    Kind.PERFORMANCE: ContextKind.PERFORMANCE,
}


class _Projection:
    def __init__(self, access, day, creative):
        self.access = access
        self.day = day
        self.iso_day = day.isoformat()
        self.creative = creative

    def _canonical_keys(self, nodes):
        canonical = {key: key for key in nodes if key.kind not in CREATIVE}
        if self.creative is None:
            return canonical
        identity = self.creative.identity
        for key in nodes:
            if key.kind not in CREATIVE:
                continue
            canonical_id = identity.canonical(key.id)
            entity = identity.index.entities.get(canonical_id)
            if entity is not None and entity.kind.value == key.kind.value:
                target = Key(key.kind, canonical_id)
                if target in nodes:
                    canonical[key] = target
        return canonical

    def _restricted(self, row):
        return (
            row.period.includes(self.day)
            and row.proof.state in (ClaimState.DISPUTED, ClaimState.WITHDRAWN)
            and _allows(self.access.restriction_allowed, row, error_result=True)
        )

    def _aliases(self, rows, canonical):
        eligible = []
        blocked = set()
        for row in rows:
            key = canonical.get(row.key)
            if key is None:
                continue
            assertion = (key, name_key(row.text))
            if self._restricted(row):
                blocked.add(assertion)
            elif self.access.admits(row, self.access.alias_allowed, self.day):
                eligible.append((assertion, row))
        return tuple(
            Alias(key, row.text, row.visibility, row.proof, row.period)
            for (key, text), row in eligible
            if (key, text) not in blocked
        )

    def _edges(self, rows, canonical):
        eligible = []
        blocked = set()
        for row in rows:
            source, target = canonical.get(row.source), canonical.get(row.target)
            if (source is None or target is None or source == target
                    or (row.occurred_on is not None and row.occurred_on > self.iso_day)):
                continue
            assertion = (
                source,
                row.relation,
                target,
                row.occurred_on,
                row.version,
                row.specification,
            )
            if self._restricted(row):
                blocked.add(assertion)
            elif self.access.admits(row, self.access.edge_allowed, self.day):
                eligible.append((assertion, row))
        return [
            Link(
                source,
                relation.value,
                target,
                row.proof.claim_id,
                row.proof.evidence,
                row.occurred_on,
                row.version,
                row.specification,
            )
            for assertion, row in eligible
            if assertion not in blocked
            for source, relation, target, _, _, _ in (assertion,)
        ]

    def _creative_links(self, visible, canonical) -> Iterable[Link]:
        if self.creative is None:
            return
        identities = {key.id: key for key in visible if key.kind in CREATIVE}
        for target in sorted(visible):
            context = _CREATIVE_TARGETS.get(target.kind)
            if context is not None:
                production = self.creative.index.targets.get((context, target.id))
                occurred = (
                    production.occurred_on.isoformat()
                    if production and production.occurred_on
                    else None
                )
                if occurred is not None and occurred > self.iso_day:
                    continue
                for credit in self.creative.credits_for_target(context, target.id):
                    subject = identities.get(credit.subject_id)
                    if (
                        subject is not None
                        and canonical.get(Key(subject.kind, credit.source_subject_id)) == subject
                        and self._allows_creative(credit)
                    ):
                        yield Link(
                            subject,
                            "credited_on",
                            target,
                            credit.claim_id,
                            credit.evidence,
                            occurred_on=occurred,
                            role=credit.role_id.value,
                            source_identity_id=credit.source_subject_id,
                        )
            if target.kind in CREATIVE:
                for affiliation in self.creative.affiliations_for(target.id):
                    counterpart = identities.get(affiliation.counterpart_id)
                    if (
                        affiliation.subject_id == target.id
                        and counterpart is not None
                        and self._allows_creative(affiliation)
                    ):
                        yield Link(
                            target,
                            affiliation.relation.value,
                            counterpart,
                            affiliation.claim_id,
                            affiliation.evidence,
                        )

    def _allows_creative(self, row):
        return self.access.evidence(row.evidence) and _allows(self.access.creative_allowed, row)

    def read(
        self, revision, nodes: Iterable[Node], aliases: Iterable[Alias], edges: Iterable[Edge]
    ):
        source_nodes = {
            node.key: node
            for node in nodes
            if self.access.admits(node, self.access.node_allowed, self.day)
            and (not self.access.public or node.key.kind is not Kind.CLIENT)
        }
        canonical = self._canonical_keys(source_nodes)
        visible = {key: source_nodes[key] for key in sorted(set(canonical.values()))}
        admitted_aliases = self._aliases(aliases, canonical)
        links = self._edges(edges, canonical)
        links.extend(self._creative_links(visible, canonical))
        return GraphRead(
            revision,
            MappingProxyType(visible),
            tuple(sorted(admitted_aliases, key=lambda row: row.proof.claim_id)),
            tuple(
                sorted(links, key=lambda row: (row.source, row.relation, row.target, row.claim_id))
            ),
        )
