"""Explicit creative roles, dated affiliations and public profile projections."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from types import MappingProxyType

from ..contracts import ContractError, EvidenceRef, Visibility, opaque_id, require_version
from ..identity import IdentityView
from ..identity.contracts import (
    ClaimState,
    EntityKind,
    IdentitySnapshot,
    Name,
    NameKind,
    Period,
    ProfileFact,
    Proof,
    array,
    iso_date,
    name_key,
    parse_fields,
    wire,
)


class ContextKind(StrEnum):
    WORK = "work"
    PERFORMANCE = "performance"
    PROJECT = "project"


class Role(StrEnum):
    VJ = "vj"
    VISUAL_ARTIST = "visual_artist"
    CREATIVE_DIRECTOR = "creative_director"
    DEVELOPER = "developer"
    PROJECTION_MAPPING_SPECIALIST = "projection_mapping_specialist"
    AUDIOVISUAL_TECHNICIAN = "audiovisual_technician"
    FILMMAKER = "filmmaker"
    PRODUCTION_CREW = "production_crew"
    PRODUCTION_STUDIO = "production_studio"


class Relation(StrEnum):
    MEMBER = "member"
    COLLABORATOR = "collaborator"
    CLIENT = "client"


def _certainty(value):
    if type(value) is not int or not 0 <= value <= 100:
        raise ContractError("confidence must be an integer from zero to one hundred")


def _allow(check, value):
    try:
        return check(value) is True
    except Exception:
        return False


@dataclass(frozen=True, slots=True)
class CreditTarget:
    target_id: str
    kind: ContextKind
    visibility: Visibility
    proof: Proof
    work_id: str | None = None
    occurred_on: date | None = None

    def __post_init__(self):
        opaque_id(self.target_id, "production target ID")
        if (
            not isinstance(self.kind, ContextKind)
            or not isinstance(self.visibility, Visibility)
            or not isinstance(self.proof, Proof)
            or (self.occurred_on is not None and type(self.occurred_on) is not date)
        ):
            raise ContractError("invalid production target")
        if self.kind is ContextKind.PERFORMANCE:
            opaque_id(self.work_id, "performance work ID")
        elif self.work_id is not None:
            raise ContractError("work parent belongs to a performance target")

    @property
    def key(self):
        return self.kind, self.target_id

    @classmethod
    def parse(cls, raw):
        return parse_fields(
            cls,
            raw,
            kind=ContextKind,
            visibility=Visibility,
            proof=Proof.parse,
            occurred_on=iso_date,
        )


@dataclass(frozen=True, slots=True)
class Credit:
    subject_id: str
    target_kind: ContextKind
    target_id: str
    role: Role
    visibility: Visibility
    proof: Proof
    confidence: int
    production_partner_id: str | None = None
    period: Period = Period()

    def __post_init__(self):
        opaque_id(self.subject_id, "credited subject ID")
        opaque_id(self.target_id, "credited target ID")
        if self.production_partner_id is not None:
            opaque_id(self.production_partner_id, "production partner ID")
        if (
            not isinstance(self.target_kind, ContextKind)
            or not isinstance(self.role, Role)
            or not isinstance(self.visibility, Visibility)
            or not isinstance(self.proof, Proof)
            or not isinstance(self.period, Period)
        ):
            raise ContractError("invalid production credit")
        _certainty(self.confidence)

    @property
    def target(self):
        return self.target_kind, self.target_id

    @classmethod
    def parse(cls, raw):
        return parse_fields(
            cls,
            raw,
            target_kind=ContextKind,
            role=Role,
            visibility=Visibility,
            proof=Proof.parse,
            period=Period.parse,
        )


@dataclass(frozen=True, slots=True)
class Affiliation:
    subject_id: str
    counterpart_id: str
    relation: Relation
    visibility: Visibility
    period: Period
    proof: Proof
    confidence: int
    position_id: str | None = None

    def __post_init__(self):
        opaque_id(self.subject_id, "affiliation subject")
        opaque_id(self.counterpart_id, "affiliation counterpart")
        if self.position_id is not None:
            opaque_id(self.position_id, "affiliation position")
        if (
            self.subject_id == self.counterpart_id
            or not isinstance(self.relation, Relation)
            or not isinstance(self.visibility, Visibility)
            or not isinstance(self.period, Period)
            or not isinstance(self.proof, Proof)
        ):
            raise ContractError("invalid affiliation")
        _certainty(self.confidence)

    @classmethod
    def parse(cls, raw):
        return parse_fields(
            cls,
            raw,
            relation=Relation,
            visibility=Visibility,
            period=Period.parse,
            proof=Proof.parse,
        )


@dataclass(frozen=True, slots=True)
class ProductionAccess:
    target_allowed: Callable[[CreditTarget], bool]
    credit_allowed: Callable[[Credit], bool]
    affiliation_allowed: Callable[[Affiliation], bool]
    restriction_allowed: Callable[[Credit], bool]
    affiliation_restriction_allowed: Callable[[Affiliation], bool] = lambda _: False


@dataclass(frozen=True, slots=True)
class CreditEdge:
    claim_id: str
    subject_id: str
    source_subject_id: str
    target_kind: ContextKind
    target_id: str
    role_id: Role
    evidence: EvidenceRef
    confidence: int
    production_partner_id: str | None

    def attribution_fields(self):
        """The media Attribution contract uses these three fields."""
        return {
            "subject_id": self.subject_id,
            "role_id": self.role_id.value,
            "evidence": self.evidence,
        }


@dataclass(frozen=True, slots=True)
class AffiliationEdge:
    claim_id: str
    subject_id: str
    counterpart_id: str
    relation: Relation
    position_id: str | None
    period: Period
    evidence: EvidenceRef
    confidence: int


@dataclass(frozen=True, slots=True)
class PublicProfile:
    entity_id: str
    kind: EntityKind
    display_name: Name
    aliases: tuple[Name, ...]
    facts: tuple[ProfileFact, ...]
    credits: tuple[CreditEdge, ...]
    affiliations: tuple[AffiliationEdge, ...]

    def to_wire(self):
        return {"schema_version": "1", **wire(self)}


class ProductionIndex:
    """Index explicit edges. Membership and credit are independent claims."""

    def __init__(
        self,
        snapshot: IdentitySnapshot,
        targets: tuple[CreditTarget, ...],
        credits: tuple[Credit, ...],
        affiliations: tuple[Affiliation, ...],
    ):
        for rows, cls in ((targets, CreditTarget), (credits, Credit), (affiliations, Affiliation)):
            if (
                not isinstance(rows, tuple)
                or len(rows) > 50000
                or any(not isinstance(item, cls) for item in rows)
            ):
                raise ContractError("invalid production record batch")
        self.snapshot_digest = snapshot.digest
        entities = {entity.entity_id: entity for entity in snapshot.entities}
        known_targets = {row.key: row for row in targets}
        if len(known_targets) != len(targets):
            raise ContractError("duplicate production target")
        claims = [row.proof.claim_id for row in (*targets, *credits, *affiliations)]
        identity_claims = {
            claim.proof.claim_id
            for row in snapshot.entities
            for claim in (*row.names, *row.anchors, *row.facts)
        }
        identity_claims.update(row.proof.claim_id for row in snapshot.practitioners)
        if len(set(claims)) != len(claims) or set(claims) & identity_claims:
            raise ContractError("duplicate production claim ID")
        for row in targets:
            if (
                row.kind is ContextKind.PERFORMANCE
                and (ContextKind.WORK, row.work_id) not in known_targets
            ):
                raise ContractError("performance target has no work")
        by_target = defaultdict(list)
        for row in credits:
            subject = entities.get(row.subject_id)
            if subject is None or row.target not in known_targets:
                raise ContractError("credit has missing subject or target")
            if row.role is Role.PRODUCTION_STUDIO and subject.kind not in (
                EntityKind.STUDIO,
                EntityKind.COLLECTIVE,
                EntityKind.TEAM,
            ):
                raise ContractError("studio production credit requires an organization")
            if row.production_partner_id is not None:
                partner = entities.get(row.production_partner_id)
                if partner is None or partner.kind is EntityKind.PERSON:
                    raise ContractError("credit production partner must be a known organization")
            by_target[row.target].append(row)
        for row in affiliations:
            entity = entities.get(row.counterpart_id)
            if row.subject_id not in entities or entity is None:
                raise ContractError("affiliation has missing endpoint")
            if row.relation is Relation.MEMBER and entity.kind is EntityKind.PERSON:
                raise ContractError("membership counterpart must be a group")
        self.targets = MappingProxyType(known_targets)
        self.credits = credits
        self.affiliations = affiliations
        self._by_target = {key: tuple(rows) for key, rows in by_target.items()}

    @classmethod
    def parse(cls, snapshot, raw):
        if not isinstance(raw, Mapping) or raw.keys() != {
            "schema_version",
            "identity_snapshot_digest",
            "targets",
            "credits",
            "affiliations",
        }:
            raise ContractError("invalid production manifest fields")
        require_version(raw["schema_version"])
        if raw["identity_snapshot_digest"] != snapshot.digest:
            raise ContractError("production manifest identity snapshot differs")
        return cls(
            snapshot,
            array(raw["targets"], CreditTarget.parse, 50000),
            array(raw["credits"], Credit.parse, 50000),
            array(raw["affiliations"], Affiliation.parse, 50000),
        )

    def to_wire(self):
        return {
            "schema_version": "1",
            "identity_snapshot_digest": self.snapshot_digest,
            "targets": wire(tuple(self.targets.values())),
            "credits": wire(self.credits),
            "affiliations": wire(self.affiliations),
        }

    def view(self, identity: IdentityView, access: ProductionAccess):
        if identity.index.snapshot.digest != self.snapshot_digest or not isinstance(
            access, ProductionAccess
        ):
            raise ContractError(
                "production projection requires matching identity and access policy"
            )
        return ProductionView(self, identity, access)


class ProductionView:
    def __init__(self, index, identity, access):
        self.index = index
        self.identity = identity
        self.access = access

    def _visible(self, visibility):
        return not self.identity.access.public or visibility is Visibility.PUBLIC

    def _target(self, target):
        if target is None or not self._visible(target.visibility):
            return False
        if not _allow(self.access.target_allowed, target) or not self.identity.access.admits_proof(
            target.proof
        ):
            return False
        if target.work_id is not None:
            return self._target(self.index.targets[(ContextKind.WORK, target.work_id)])
        return True

    @staticmethod
    def _restricted(row, allowed):
        if (
            row.proof.state not in (ClaimState.DISPUTED, ClaimState.WITHDRAWN)
            or not row.proof.evidence.reviewed
        ):
            return False
        try:
            return allowed(row) is True
        except Exception:
            return True

    def _credits(self, target_key, subject_id=None):
        target = self.index.targets.get(target_key)
        if not self._target(target):
            return ()
        credit_date = target.occurred_on or self.identity.as_of
        blocked = set()
        selected = []
        for row in self.index._by_target.get(target_key, ()):
            if not row.period.includes(credit_date):
                continue
            # A restricted correction may suppress an otherwise public claim. It never appears in output.
            restricted = self._restricted(row, self.access.restriction_allowed)
            visible = (
                self._visible(row.visibility)
                and _allow(self.access.credit_allowed, row)
                and self.identity.access.admits_proof(row.proof)
            )
            if not restricted and not visible:
                continue
            canonical = self.identity.canonical(row.subject_id)
            if canonical is None or (subject_id is not None and canonical != subject_id):
                continue
            key = canonical, row.role
            if restricted:
                blocked.add(key)
                continue
            partner = (
                self.identity.canonical(row.production_partner_id)
                if row.production_partner_id
                else None
            )
            if row.production_partner_id is not None and partner is None:
                continue
            selected.append(
                (
                    key,
                    CreditEdge(
                        row.proof.claim_id,
                        canonical,
                        row.subject_id,
                        row.target_kind,
                        row.target_id,
                        row.role,
                        row.proof.evidence,
                        row.confidence,
                        partner,
                    ),
                )
            )
        return tuple(
            sorted(
                (
                    edge
                    for key, edge in selected
                    if key not in blocked and self.identity.access.admits_evidence(edge.evidence)
                ),
                key=lambda edge: (edge.subject_id, edge.role_id, edge.claim_id),
            )
        )

    def credits_for_target(self, kind: ContextKind, target_id: str):
        opaque_id(target_id, "credit target ID")
        if not isinstance(kind, ContextKind):
            raise ContractError("credit target kind required")
        rows = self._credits((kind, target_id))
        return rows if self.identity.current() else ()

    def credits_for_entity(self, entity_id: str):
        subject = self.identity.canonical(entity_id)
        if subject is None:
            return ()
        targets = {
            row.target
            for row in self.index.credits
            if self._visible(row.visibility)
            and _allow(self.access.credit_allowed, row)
            and self.identity.access.admits_proof(row.proof)
            and self.identity.canonical(row.subject_id) == subject
        }
        rows = tuple(edge for target in sorted(targets) for edge in self._credits(target, subject))
        return rows if self.identity.current() else ()

    def credits_for_practitioner(self, practitioner_id: str):
        identified = self.identity.practitioner(practitioner_id)
        if identified is None:
            return ()
        return self.credits_for_entity(identified[0])

    def affiliations_for(self, entity_id: str):
        canonical = self.identity.canonical(entity_id)
        if canonical is None:
            return ()
        result = []
        blocked = set()
        for row in self.index.affiliations:
            if not row.period.includes(self.identity.as_of) or (
                self.identity.access.public and row.relation is Relation.CLIENT
            ):
                continue
            restricted = self._restricted(row, self.access.affiliation_restriction_allowed)
            visible = (
                self._visible(row.visibility)
                and _allow(self.access.affiliation_allowed, row)
                and self.identity.access.admits_proof(row.proof)
            )
            if not restricted and not visible:
                continue
            subject = self.identity.canonical(row.subject_id)
            counterpart = self.identity.canonical(row.counterpart_id)
            if (
                subject is not None
                and counterpart is not None
                and subject != counterpart
                and canonical in (subject, counterpart)
            ):
                key = subject, counterpart, row.relation
                if restricted:
                    blocked.add(key)
                else:
                    result.append(
                        (
                            key,
                            AffiliationEdge(
                                row.proof.claim_id,
                                subject,
                                counterpart,
                                row.relation,
                                row.position_id,
                                row.period,
                                row.proof.evidence,
                                row.confidence,
                            ),
                        )
                    )
        rows = [
            edge
            for key, edge in result
            if key not in blocked and self.identity.access.admits_evidence(edge.evidence)
        ]
        return (
            tuple(sorted(rows, key=lambda edge: edge.claim_id)) if self.identity.current() else ()
        )

    def public_profile(self, entity_id: str):
        if not self.identity.access.public:
            raise PermissionError("public projection requires a public identity view")
        canonical = self.identity.canonical(entity_id)
        if canonical is None:
            return None
        claims = self.identity.claims(canonical)
        choices = [(origin, claim) for origin, claim in claims if isinstance(claim, Name)]

        def sort_name(item):
            origin, name = item
            return (
                name.kind not in (NameKind.PROFESSIONAL, NameKind.STAGE),
                origin != canonical,
                name.kind is not NameKind.PROFESSIONAL,
                name_key(name.text),
                name.proof.claim_id,
            )

        names = [name for _, name in sorted(choices, key=sort_name)]
        if not names or names[0].kind not in (NameKind.PROFESSIONAL, NameKind.STAGE):
            return None
        facts = tuple(
            sorted(
                (claim for _, claim in claims if isinstance(claim, ProfileFact)),
                key=lambda row: row.proof.claim_id,
            )
        )
        credits = self.credits_for_entity(canonical)
        affiliations = self.affiliations_for(canonical)
        if not self.identity.current() or any(
            not self.identity.access.admits_proof(claim.proof) for claim in [*names, *facts]
        ):
            return None
        return PublicProfile(
            canonical,
            self.identity.index.entities[canonical].kind,
            names[0],
            tuple(names[1:]),
            facts,
            credits,
            affiliations,
        )
