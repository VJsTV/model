"""Version 1 of the local audiovisual catalogue."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from math import isfinite

from ..contracts import ContractError, Visibility, opaque_id, require_version
from ..identity.contracts import (
    ClaimState,
    Period,
    Proof,
    array,
    fingerprint,
    label,
    parse_fields,
    wire,
)


class Kind(StrEnum):
    PERSON = "person"
    STUDIO = "studio"
    COLLECTIVE = "collective"
    TEAM = "team"
    CLIENT = "client"
    PROJECT = "project"
    WORK = "work"
    PERFORMANCE = "performance"
    RECORDING = "recording"
    MEDIA_EDITION = "media_edition"
    ASSET = "asset"
    SCENE = "scene"
    LOOP_PACK = "loop_pack"
    REFERENCE = "reference"
    FESTIVAL = "festival"
    EVENT_EDITION = "event_edition"
    VENUE = "venue"
    INSTITUTION = "institution"
    MUSEUM = "museum"
    LOCATION = "location"
    INSTALLATION = "installation"
    EXHIBITION = "exhibition"
    SOFTWARE = "software"
    HARDWARE = "hardware"
    SYSTEM = "system"
    PROTOCOL = "protocol"
    TECHNIQUE = "technique"
    AESTHETIC = "aesthetic"
    FORMAT = "format"
    CAPABILITY = "capability"


CREATIVE = frozenset({Kind.PERSON, Kind.STUDIO, Kind.COLLECTIVE, Kind.TEAM})
PRODUCTIONS = frozenset(
    {Kind.PROJECT, Kind.WORK, Kind.PERFORMANCE, Kind.INSTALLATION, Kind.EXHIBITION}
)
INSTITUTIONS = frozenset({Kind.INSTITUTION, Kind.MUSEUM})
TECHNOLOGY = frozenset({Kind.SOFTWARE, Kind.HARDWARE, Kind.SYSTEM, Kind.PROTOCOL})
VOCABULARY = TECHNOLOGY | {Kind.TECHNIQUE, Kind.AESTHETIC, Kind.FORMAT, Kind.CAPABILITY}


class Relation(StrEnum):
    PART_OF_PROJECT = "part_of_project"
    PERFORMANCE_OF = "performance_of"
    RECORDING_OF = "recording_of"
    MEDIA_EDITION_OF = "media_edition_of"
    ASSET_OF = "asset_of"
    SCENE_OF = "scene_of"
    PART_OF_PACK = "part_of_pack"
    REFERENCES = "references"
    EDITION_OF_FESTIVAL = "edition_of_festival"
    PROGRAMMED_AT = "programmed_at"
    HELD_AT = "held_at"
    LOCATED_IN = "located_in"
    HOSTED_BY = "hosted_by"
    OPERATED_BY = "operated_by"
    COMMISSIONED_BY = "commissioned_by"
    VERIFIED_USE = "verified_use"
    REPORTED_USE = "reported_use"
    COMPATIBLE_WITH = "compatible_with"
    DEMONSTRATES = "demonstrates"
    HAS_AESTHETIC = "has_aesthetic"
    HAS_FORMAT = "has_format"
    REQUIRES = "requires"
    NARROWER_THAN = "narrower_than"


SIGNATURES = {
    Relation.PART_OF_PROJECT: (PRODUCTIONS, {Kind.PROJECT}),
    Relation.PERFORMANCE_OF: ({Kind.PERFORMANCE}, {Kind.WORK, Kind.INSTALLATION}),
    Relation.RECORDING_OF: ({Kind.RECORDING}, {Kind.PERFORMANCE}),
    Relation.MEDIA_EDITION_OF: ({Kind.MEDIA_EDITION}, {Kind.RECORDING}),
    Relation.ASSET_OF: ({Kind.ASSET}, {Kind.RECORDING, Kind.MEDIA_EDITION, Kind.LOOP_PACK}),
    Relation.SCENE_OF: ({Kind.SCENE}, {Kind.RECORDING, Kind.MEDIA_EDITION}),
    Relation.PART_OF_PACK: ({Kind.WORK, Kind.RECORDING}, {Kind.LOOP_PACK}),
    Relation.REFERENCES: (PRODUCTIONS | {Kind.RECORDING}, {Kind.REFERENCE}),
    Relation.EDITION_OF_FESTIVAL: ({Kind.EVENT_EDITION}, {Kind.FESTIVAL}),
    Relation.PROGRAMMED_AT: (
        {Kind.PERFORMANCE, Kind.INSTALLATION, Kind.EXHIBITION},
        {Kind.EVENT_EDITION},
    ),
    Relation.HELD_AT: (
        {Kind.EVENT_EDITION, Kind.PERFORMANCE, Kind.INSTALLATION, Kind.EXHIBITION},
        {Kind.VENUE},
    ),
    Relation.LOCATED_IN: ({Kind.VENUE, Kind.LOCATION} | INSTITUTIONS, {Kind.LOCATION}),
    Relation.HOSTED_BY: (PRODUCTIONS | {Kind.EVENT_EDITION}, INSTITUTIONS),
    Relation.OPERATED_BY: ({Kind.VENUE}, INSTITUTIONS),
    Relation.COMMISSIONED_BY: (PRODUCTIONS, {Kind.CLIENT, Kind.STUDIO, Kind.COLLECTIVE} | INSTITUTIONS),
    Relation.VERIFIED_USE: (PRODUCTIONS, TECHNOLOGY),
    Relation.REPORTED_USE: (PRODUCTIONS, TECHNOLOGY),
    Relation.COMPATIBLE_WITH: (TECHNOLOGY, TECHNOLOGY),
    Relation.DEMONSTRATES: (PRODUCTIONS, {Kind.CAPABILITY, Kind.TECHNIQUE}),
    Relation.HAS_AESTHETIC: (PRODUCTIONS, {Kind.AESTHETIC}),
    Relation.HAS_FORMAT: (PRODUCTIONS, {Kind.FORMAT}),
    Relation.REQUIRES: (PRODUCTIONS, {Kind.CAPABILITY} | TECHNOLOGY),
    Relation.NARROWER_THAN: (VOCABULARY, VOCABULARY),
}

MAX_RECORDS = 50_000


@dataclass(frozen=True, slots=True, order=True)
class Key:
    kind: Kind
    id: str

    def __post_init__(self):
        if not isinstance(self.kind, Kind):
            raise ContractError("invalid catalogue entity kind")
        opaque_id(self.id, "catalogue entity ID")

    @classmethod
    def parse(cls, raw):
        return parse_fields(cls, raw, kind=Kind)


@dataclass(frozen=True, slots=True)
class Node:
    key: Key
    label: str
    visibility: Visibility
    proof: Proof
    period: Period = Period()

    def __post_init__(self):
        label(self.label, "catalogue label")
        if not isinstance(self.key, Key):
            raise ContractError("invalid catalogue key")
        _claim_fields(self.visibility, self.proof, self.period)

    @classmethod
    def parse(cls, raw):
        return parse_fields(cls, raw, key=Key.parse, **_CLAIM_PARSERS)


@dataclass(frozen=True, slots=True)
class Alias:
    key: Key
    text: str
    visibility: Visibility
    proof: Proof
    period: Period = Period()

    def __post_init__(self):
        label(self.text, "catalogue alias")
        if not isinstance(self.key, Key):
            raise ContractError("invalid catalogue alias key")
        _claim_fields(self.visibility, self.proof, self.period)

    @classmethod
    def parse(cls, raw):
        return parse_fields(cls, raw, key=Key.parse, **_CLAIM_PARSERS)


SPEC_UNITS = {
    "width": "px",
    "height": "px",
    "frame_rate": "Hz",
    "projector_count": "count",
    "audio_channels": "count",
    "luminous_flux": "lm",
    "latency": "ms",
}


@dataclass(frozen=True, slots=True)
class Specification:
    metric: str
    value: int | float
    unit: str

    def __post_init__(self):
        if (
            not isinstance(self.metric, str)
            or SPEC_UNITS.get(self.metric) != self.unit
            or self.unit is None
        ):
            raise ContractError("unsupported specification metric or unit")
        if (
            type(self.value) not in (int, float)
            or not 0 < self.value <= 10**12
            or not isfinite(self.value)
        ):
            raise ContractError("invalid specification value")
        if self.unit in ("px", "count") and type(self.value) is not int:
            raise ContractError("specification requires an integer")

    @classmethod
    def parse(cls, raw):
        return parse_fields(cls, raw)


@dataclass(frozen=True, slots=True)
class Edge:
    source: Key
    relation: Relation
    target: Key
    visibility: Visibility
    proof: Proof
    period: Period = Period()
    occurred_on: str | None = None
    version: str | None = None
    specification: Specification | None = None

    def __post_init__(self):
        if not isinstance(self.source, Key) or not isinstance(self.target, Key):
            raise ContractError("invalid catalogue edge endpoint")
        if not isinstance(self.relation, Relation) or self.source == self.target:
            raise ContractError("invalid catalogue relationship")
        sources, targets = SIGNATURES[self.relation]
        if self.source.kind not in sources or self.target.kind not in targets:
            raise ContractError("catalogue relation has incompatible endpoint types")
        if self.relation is Relation.NARROWER_THAN and self.source.kind != self.target.kind:
            raise ContractError("taxonomy edges require matching vocabulary types")
        _claim_fields(self.visibility, self.proof, self.period)
        if self.occurred_on is not None:
            try:
                if date.fromisoformat(self.occurred_on).isoformat() != self.occurred_on:
                    raise ValueError
            except (TypeError, ValueError):
                raise ContractError("occurrence requires an ISO calendar date") from None
        if self.version is not None:
            if self.target.kind not in TECHNOLOGY:
                raise ContractError("version requires a technology endpoint")
            label(self.version, "technology version", 80)
        if self.specification is not None and (
            self.relation is not Relation.REQUIRES
            or not isinstance(self.specification, Specification)
        ):
            raise ContractError("a technical specification belongs to a requirement")

    @classmethod
    def parse(cls, raw):
        return parse_fields(
            cls,
            raw,
            source=Key.parse,
            relation=Relation,
            target=Key.parse,
            specification=Specification.parse,
            **_CLAIM_PARSERS,
        )


def _claim_fields(visibility, proof, period):
    if (
        not isinstance(visibility, Visibility)
        or not isinstance(proof, Proof)
        or not isinstance(period, Period)
    ):
        raise ContractError("invalid catalogue claim")
    if proof.state in (ClaimState.DISPUTED, ClaimState.WITHDRAWN) and not proof.evidence.reviewed:
        raise ContractError("catalogue restrictions require reviewed evidence")


_CLAIM_PARSERS = {"visibility": Visibility, "proof": Proof.parse, "period": Period.parse}


@dataclass(frozen=True, slots=True)
class Snapshot:
    revision: str
    identity_snapshot_digest: str
    nodes: tuple[Node, ...]
    aliases: tuple[Alias, ...]
    edges: tuple[Edge, ...]

    def __post_init__(self):
        opaque_id(self.revision, "catalogue source revision")
        digest = self.identity_snapshot_digest
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or set(digest) - set("0123456789abcdef")
        ):
            raise ContractError("catalogue requires an identity snapshot digest")
        for rows, record_type in ((self.nodes, Node), (self.aliases, Alias), (self.edges, Edge)):
            if (
                not isinstance(rows, tuple)
                or len(rows) > MAX_RECORDS
                or any(not isinstance(row, record_type) for row in rows)
            ):
                raise ContractError("invalid or oversized catalogue batch")

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict):
            raise ContractError("invalid catalogue manifest")
        require_version(raw.get("schema_version"))
        return parse_fields(
            cls,
            {key: value for key, value in raw.items() if key != "schema_version"},
            nodes=lambda rows: array(rows, Node.parse, MAX_RECORDS),
            aliases=lambda rows: array(rows, Alias.parse, MAX_RECORDS),
            edges=lambda rows: array(rows, Edge.parse, MAX_RECORDS),
        )

    def to_wire(self):
        return {"schema_version": "1", **wire(self)}

    @property
    def digest(self):
        rows = self.to_wire()
        for collection in ("nodes", "aliases", "edges"):
            rows[collection] = tuple(
                sorted(rows[collection], key=lambda row: row["proof"]["claim_id"])
            )
        return fingerprint(rows)
