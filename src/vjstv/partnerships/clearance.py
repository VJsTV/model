"""Revision-bound brand association, rights, disclosure and local staging gates."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import re
from threading import RLock

from ..contracts import ContractError, Decision, EvidenceRef, _wire_object, opaque_id, require_version
from ..rights import RightsAction, RightsLayer, RightsScope, RightsUse
from ..rights_policy import RightsEngine
from .brands import (
    Format, Prospects, Scope, Window, _country, _enum, _ids, _refs, _sha, _stamp, _time, _tuple, _yes, citations, digest,
)


class Surface(StrEnum):
    BROADCAST = "broadcast"
    PLATFORM = "platform"
    VENUE = "venue"


class Use(StrEnum):
    UNDERWRITING = "underwriting"
    PAID_PLACEMENT = "paid_placement"
    ENDORSEMENT = "endorsement"
    EDITED_EXCERPT = "edited_excerpt"
    REPLAY = "replay"


class Label(StrEnum):
    SPONSORED = "sponsored"
    PAID_PARTNERSHIP = "paid_partnership"
    FUNDED_BY = "funded_by"


class ReviewKind(StrEnum):
    ASSET = "asset"
    INVENTORY = "inventory"
    EDITORIAL = "editorial"
    RIGHTS = "rights"
    VENUE = "venue"
    ASSOCIATION = "artist_association"
    LIKENESS = "likeness"
    CAMPAIGN = "campaign_approver"


class Code(StrEnum):
    CLEARED = "cleared_for_draft"
    UNAVAILABLE = "clearance_unavailable"
    CAMPAIGN = "campaign_requires_review"
    SCOPE = "creative_outside_campaign_scope"
    DISCLOSURE = "appropriate_disclosure_required"
    VETO = "artist_clearance_unavailable"
    CONFLICT = "competing_sponsor_exclusivity"
    ADJACENCY = "adjacent_brand_review_required"
    APPROVAL = "current_independent_approval_required"
    DECLINED = "creative_review_declined"
    RIGHTS = "creative_rights_unavailable"
    MUSIC = "music_lineage_requires_review"
    WINDOW = "clearance_window_incomplete"


@dataclass(frozen=True, slots=True)
class Disclosure:
    label: Label
    placement: Surface
    brand_id: str
    locale: str
    text_digest: str

    def __post_init__(self):
        opaque_id(self.brand_id, "disclosed brand")
        _sha(self.text_digest)
        if (not isinstance(self.label, Label) or not isinstance(self.placement, Surface)
                or not isinstance(self.locale, str) or re.fullmatch(r"[a-z]{2,3}(?:-[A-Z]{2})?", self.locale) is None):
            raise ContractError("invalid sponsorship disclosure")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(_enum(Label, raw["label"]), _enum(Surface, raw["placement"]), raw["brand_id"],
                   raw["locale"], raw["text_digest"])


@dataclass(frozen=True, slots=True)
class Creative:
    tenant: str
    campaign_id: str
    campaign_revision: int
    campaign_digest: str
    brand_id: str
    brand_revision: str
    programme: str
    programme_revision: str
    programme_evidence: EvidenceRef
    format: Format
    edition: str
    rendition: str
    media_revision: str
    asset_digest: str
    music_digests: tuple[str, ...]
    artists: tuple[str, ...]
    likeness: tuple[str, ...]
    logo_digest: str
    copy_digest: str
    surface: Surface
    channel: str
    territory: str
    window: Window
    use: Use
    agreement_revision: str
    tags: tuple[str, ...]
    disclosure: Disclosure | None
    venue: str | None = None
    edited: bool = False

    def __post_init__(self):
        for value in (self.tenant, self.campaign_id, self.brand_id, self.brand_revision, self.programme,
                      self.programme_revision, self.edition, self.rendition, self.media_revision,
                      self.channel, self.agreement_revision):
            opaque_id(value, "creative identifier")
        if self.venue is not None:
            opaque_id(self.venue, "venue identifier")
        _country(self.territory)
        _refs((self.programme_evidence,), public=True)
        for values in (self.artists, self.likeness, self.music_digests, self.tags):
            _ids(values)
        for value in (self.campaign_digest, self.asset_digest, self.logo_digest, self.copy_digest, *self.music_digests):
            _sha(value)
        if (type(self.campaign_revision) is not int or not 1 <= self.campaign_revision < 10**6
                or type(self.edited) is not bool or not self.artists or not set(self.likeness) <= set(self.artists)
                or self.programme_evidence.source_revision != self.programme_revision
                or not isinstance(self.format, Format) or not isinstance(self.surface, Surface)
                or not isinstance(self.window, Window) or not isinstance(self.use, Use)
                or self.disclosure is not None and not isinstance(self.disclosure, Disclosure)
                or self.surface is Surface.VENUE and self.venue is None):
            raise ContractError("invalid sponsored creative scope")

    def to_wire(self):
        return {"schema_version": "1", **asdict(self), "window": self.window.to_wire(),
                **{name: list(getattr(self, name)) for name in ("music_digests", "artists", "likeness", "tags")}}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__})
        require_version(raw["schema_version"])
        fields = {key: value for key, value in raw.items() if key != "schema_version"}
        for name, kind in (("format", Format), ("surface", Surface), ("use", Use)):
            fields[name] = _enum(kind, fields[name])
        for name in ("music_digests", "artists", "likeness", "tags"):
            fields[name] = _tuple(fields[name])
        fields["window"] = Window.parse(fields["window"])
        fields["programme_evidence"] = EvidenceRef.parse(fields["programme_evidence"])
        if fields["disclosure"] is not None:
            fields["disclosure"] = Disclosure.parse(fields["disclosure"])
        return cls(**fields)

    @property
    def fingerprint(self):
        return digest(self.to_wire())

    def rights_uses(self):
        actions = [RightsAction.COMMERCIAL_CAMPAIGN]
        if self.surface is Surface.BROADCAST:
            actions.append(RightsAction.BROADCAST)
        elif self.surface is Surface.PLATFORM:
            actions.append(RightsAction.PUBLISH)
        if self.use is Use.EDITED_EXCERPT or self.edited:
            actions.append(RightsAction.EDIT)
        return tuple(RightsUse(
            RightsScope(self.brand_id, self.edition, self.rendition, self.media_revision,
                        self.channel, action, self.fingerprint),
            self.territory, self.agreement_revision,
        ) for action in actions)


@dataclass(frozen=True, slots=True)
class Approval:
    creative_digest: str
    kind: ReviewKind
    subject: str
    reviewer: str
    decision: Decision
    approved_at: datetime
    expires_at: datetime
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        _sha(self.creative_digest)
        opaque_id(self.subject, "clearance subject")
        opaque_id(self.reviewer, "clearance reviewer")
        _refs(self.evidence)
        if (not isinstance(self.kind, ReviewKind) or not isinstance(self.decision, Decision)
                or _stamp(self.approved_at) >= _stamp(self.expires_at)):
            raise ContractError("invalid creative approval")

    def to_wire(self):
        return {**asdict(self), "approved_at": _stamp(self.approved_at), "expires_at": _stamp(self.expires_at),
                "evidence": [asdict(ref) for ref in self.evidence]}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(raw["creative_digest"], _enum(ReviewKind, raw["kind"]), raw["subject"], raw["reviewer"],
                   _enum(Decision, raw["decision"]), _time(raw["approved_at"]), _time(raw["expires_at"]),
                   _tuple(raw["evidence"], EvidenceRef.parse))


@dataclass(frozen=True, slots=True)
class Veto:
    artist: str
    effective_at: datetime
    evidence: EvidenceRef
    brand_id: str | None = None
    campaign_id: str | None = None
    category: str | None = None

    def __post_init__(self):
        opaque_id(self.artist, "vetoing artist")
        _stamp(self.effective_at)
        _refs((self.evidence,))
        for value in (self.brand_id, self.campaign_id, self.category):
            if value is not None:
                opaque_id(value, "veto scope")

    def matches(self, creative, category):
        return (
            self.artist in creative.artists and _stamp(self.effective_at) < _stamp(creative.window.ends_at)
            and self.brand_id in (None, creative.brand_id)
            and self.campaign_id in (None, creative.campaign_id)
            and self.category in (None, category)
        )

    def to_wire(self):
        return {**asdict(self), "effective_at": _stamp(self.effective_at)}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(raw["artist"], _time(raw["effective_at"]), EvidenceRef.parse(raw["evidence"]), raw["brand_id"],
                   raw["campaign_id"], raw["category"])


@dataclass(frozen=True, slots=True)
class SponsorPlacement:
    brand_id: str
    category: str
    channel: str
    territory: str
    window: Window
    exclusive: bool
    adjacent_minutes: int
    competing_brands: tuple[str, ...]
    evidence: EvidenceRef

    def __post_init__(self):
        for value in (self.brand_id, self.category, self.channel):
            opaque_id(value, "sponsor inventory identifier")
        _country(self.territory)
        _refs((self.evidence,))
        _ids(self.competing_brands)
        if (not isinstance(self.window, Window) or type(self.exclusive) is not bool
                or type(self.adjacent_minutes) is not int or not 0 <= self.adjacent_minutes <= 24 * 60):
            raise ContractError("invalid sponsor inventory window")

    def intersects(self, creative):
        gap = timedelta(minutes=self.adjacent_minutes)
        padded = Window(_time(_stamp(self.window.starts_at)) - gap, _time(_stamp(self.window.ends_at)) + gap)
        return (self.brand_id != creative.brand_id and self.channel == creative.channel
                and self.territory == creative.territory and padded.overlaps(creative.window))

    def to_wire(self):
        return {**asdict(self), "window": self.window.to_wire(), "competing_brands": list(self.competing_brands)}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(raw["brand_id"], raw["category"], raw["channel"], raw["territory"], Window.parse(raw["window"]),
                   raw["exclusive"], raw["adjacent_minutes"], _tuple(raw["competing_brands"]),
                   EvidenceRef.parse(raw["evidence"]))


@dataclass(frozen=True, slots=True)
class Snapshot:
    tenant: str
    generation: int
    approvals: tuple[Approval, ...]
    placements: tuple[SponsorPlacement, ...]
    vetoes: tuple[Veto, ...]
    fingerprint: str = field(init=False)

    def __post_init__(self):
        opaque_id(self.tenant, "clearance tenant")
        if type(self.generation) is not int or not 1 <= self.generation < 2**53:
            raise ContractError("invalid clearance generation")
        for rows, kind in ((self.approvals, Approval), (self.placements, SponsorPlacement), (self.vetoes, Veto)):
            if not isinstance(rows, tuple) or len(rows) > 10_000 or any(not isinstance(row, kind) for row in rows):
                raise ContractError("invalid clearance snapshot")
        object.__setattr__(self, "fingerprint", digest(self.to_wire()))

    def to_wire(self):
        return {"tenant": self.tenant, "generation": self.generation, "schema_version": "1",
                "approvals": [row.to_wire() for row in self.approvals],
                "placements": [row.to_wire() for row in self.placements],
                "vetoes": [row.to_wire() for row in self.vetoes]}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", "tenant", "generation", "approvals", "placements", "vetoes"})
        require_version(raw["schema_version"])
        return cls(raw["tenant"], raw["generation"], _tuple(raw["approvals"], Approval.parse, limit=10_000),
                   _tuple(raw["placements"], SponsorPlacement.parse, limit=10_000),
                   _tuple(raw["vetoes"], Veto.parse, limit=10_000))

    @property
    def head(self):
        return self.generation, self.fingerprint


@dataclass(frozen=True, slots=True)
class Clearance:
    result: Decision
    code: Code
    creative_digest: str | None = None
    expires_at: datetime | None = None
    policy_head: tuple[int, str] | None = None
    rights_head: str | None = None
    evidence: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        if not isinstance(self.result, Decision) or not isinstance(self.code, Code):
            raise ContractError("invalid clearance result")
        if self.creative_digest is not None:
            _sha(self.creative_digest)
        if self.result is Decision.ALLOW:
            if (self.code is not Code.CLEARED or self.creative_digest is None or self.expires_at is None
                    or not isinstance(self.policy_head, tuple) or len(self.policy_head) != 2
                    or type(self.policy_head[0]) is not int or not 1 <= self.policy_head[0] < 2**53
                    or not self.evidence):
                raise ContractError("allowed clearance requires current authority and evidence")
            _sha(self.policy_head[1])
            _sha(self.rights_head)
            _stamp(self.expires_at)
        elif (self.expires_at is not None or self.policy_head is not None or self.rights_head is not None
              or self.code is Code.CLEARED):
            raise ContractError("blocked clearance cannot carry a permit")
        for key, revision in self.evidence:
            opaque_id(key, "clearance evidence")
            opaque_id(revision, "clearance evidence revision")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", "result", "code", "creative_digest", "expires_at", "policy_head",
                           "rights_head", "next_human_action", "citations"})
        require_version(raw["schema_version"])
        code = _enum(Code, raw["code"])
        if raw["next_human_action"] != _REMEDIATION[code]:
            raise ContractError("invalid clearance remediation")

        def pin(row):
            _wire_object(row, {"evidence_id", "source_revision"})
            return row["evidence_id"], row["source_revision"]

        return cls(_enum(Decision, raw["result"]), code, raw["creative_digest"],
                   _time(raw["expires_at"]) if raw["expires_at"] is not None else None,
                   _tuple(raw["policy_head"], limit=2) if raw["policy_head"] is not None else None,
                   raw["rights_head"], _tuple(raw["citations"], pin, limit=10_000))

    def to_wire(self):
        return {
            "schema_version": "1", "result": self.result.value, "code": self.code.value,
            "creative_digest": self.creative_digest, "expires_at": _stamp(self.expires_at) if self.expires_at else None,
            "policy_head": list(self.policy_head) if self.policy_head else None, "rights_head": self.rights_head,
            "next_human_action": _REMEDIATION[self.code],
            "citations": [{"evidence_id": key, "source_revision": revision} for key, revision in self.evidence],
        }


_REMEDIATION = {
    Code.CLEARED: "submit_draft_for_human_review",
    Code.UNAVAILABLE: "recheck_current_clearance_authority",
    Code.CAMPAIGN: "verify_current_campaign_and_mandate",
    Code.SCOPE: "review_creative_against_campaign_scope",
    Code.DISCLOSURE: "add_and_reapprove_sponsorship_disclosure",
    Code.VETO: "review_unbranded_alternative",
    Code.CONFLICT: "review_alternate_sponsor_or_slot",
    Code.ADJACENCY: "review_sponsor_adjacency",
    Code.APPROVAL: "obtain_current_independent_review",
    Code.DECLINED: "review_unbranded_alternative",
    Code.RIGHTS: "review_creative_permissions",
    Code.MUSIC: "verify_music_lineage",
    Code.WINDOW: "review_scope_and_expiry",
}


class ClearanceEngine:
    """Obtain all permissions from the owner, current snapshots and the shared rights engine."""

    def __init__(self, prospects: Prospects, rights: RightsEngine, *,
                 authorize: Callable[[Scope, Creative], bool],
                 snapshot: Callable[[Scope], Snapshot],
                 current_head: Callable[[Scope], tuple[int, str] | None],
                 verify_reviewer: Callable[[Scope, Approval, Creative], bool],
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.prospects, self.rights = prospects, rights
        self.authorize, self.snapshot, self.current_head = authorize, snapshot, current_head
        self.verify_reviewer, self.clock = verify_reviewer, clock

    def permitted(self, scope, creative):
        return (isinstance(scope, Scope) and isinstance(creative, Creative) and scope.tenant == creative.tenant
                and _yes(self.authorize, scope, creative))

    def _head_current(self, scope, snapshot):
        try:
            return isinstance(snapshot, Snapshot) and snapshot.tenant == scope.tenant and self.current_head(scope) == snapshot.head
        except Exception:
            return False

    def _approvals(self, scope, creative, campaign, snapshot, now):
        required = {(ReviewKind.ASSET, creative.asset_digest), (ReviewKind.INVENTORY, creative.channel),
                    (ReviewKind.RIGHTS, creative.asset_digest), (ReviewKind.EDITORIAL, creative.programme)}
        required.update((ReviewKind.ASSOCIATION, artist) for artist in creative.artists)
        required.update((ReviewKind.LIKENESS, artist) for artist in creative.likeness)
        required.update((ReviewKind.CAMPAIGN, reviewer) for reviewer in campaign.required_approvers)
        if creative.venue is not None:
            required.add((ReviewKind.VENUE, creative.venue))
        approvals = defaultdict(list)
        pin = creative.fingerprint
        for row in snapshot.approvals:
            if row.creative_digest == pin and (row.kind, row.subject) in required and (
                _stamp(row.approved_at) <= _stamp(now) < _stamp(row.expires_at)
            ) and _yes(self.verify_reviewer, scope, row, creative):
                approvals[row.kind, row.subject].append(row)
        if any(row.decision is Decision.DENY for items in approvals.values() for row in items):
            return Decision.DENY, ()
        selected = tuple(items[0] for _, items in sorted(approvals.items()) if len(items) == 1)
        if (len(selected) != len(required)
                or any(row.decision is not Decision.ALLOW or not self.prospects.current(scope, row.evidence)
                       or _stamp(row.expires_at) < _stamp(creative.window.ends_at)
                       or row.kind is ReviewKind.CAMPAIGN and row.reviewer != row.subject for row in selected)):
            return Decision.REVIEW, ()
        principals = {row.kind: row.reviewer for row in selected
                      if row.kind in {ReviewKind.EDITORIAL, ReviewKind.RIGHTS}}
        if principals[ReviewKind.EDITORIAL] == principals[ReviewKind.RIGHTS]:
            return Decision.REVIEW, ()
        return Decision.ALLOW, selected

    def _rights(self, creative, now):
        permits, refs = [], set()
        when = max(_time(_stamp(now)), _time(_stamp(creative.window.starts_at)))
        for use in creative.rights_uses():
            try:
                check = self.rights.decide(use, when)
            except Exception:
                return Decision.REVIEW, Code.RIGHTS, (), ()
            if check.result is not Decision.ALLOW or check.authorization is None:
                return check.result, Code.RIGHTS, (), ()
            has_music = any(item.holder.layer is RightsLayer.MUSIC for item in check.findings)
            if has_music != bool(creative.music_digests):
                return Decision.REVIEW, Code.MUSIC, (), ()
            if _stamp(check.authorization.expires_at) < _stamp(creative.window.ends_at):
                return Decision.REVIEW, Code.WINDOW, (), ()
            permits.append(check.authorization)
            refs.update((row.evidence_id, row.source_revision) for row in check.citations)
        if len({permit.head for permit in permits}) != 1:
            return Decision.REVIEW, Code.RIGHTS, (), ()
        return Decision.ALLOW, Code.CLEARED, tuple(permits), tuple(sorted(refs))

    def evaluate(self, scope, creative):
        if not self.permitted(scope, creative):
            return Clearance(Decision.DENY, Code.UNAVAILABLE)
        pin = creative.fingerprint

        def blocked(decision, code):
            return Clearance(decision, code, pin)

        try:
            current = self.prospects.campaign(scope, creative.campaign_id, creative.campaign_revision)
            snapshot = self.snapshot(scope)
        except Exception:
            return blocked(Decision.REVIEW, Code.UNAVAILABLE)
        if not self._head_current(scope, snapshot):
            return blocked(Decision.REVIEW, Code.UNAVAILABLE)
        if current is None:
            return blocked(Decision.REVIEW, Code.CAMPAIGN)
        brief, brand = current
        now = self.clock()
        if (brief.fingerprint != creative.campaign_digest or (brand.id, brand.revision)
                != (creative.brand_id, creative.brand_revision)
                or creative.format not in brief.formats or brief.fit.territory != creative.territory
                or not brief.window.covers(creative.window)
                or set(brief.creative_restrictions) & set(creative.tags)):
            return blocked(Decision.DENY, Code.SCOPE)
        if not self.prospects.current(scope, (creative.programme_evidence,)):
            return blocked(Decision.REVIEW, Code.UNAVAILABLE)
        permitted_surfaces = {
            Format.CHANNEL_UNDERWRITING: (Surface.BROADCAST,),
            Format.PLATFORM_CARD: (Surface.PLATFORM,),
            Format.PROMOTED_EVENT: (Surface.PLATFORM,),
            Format.COMMISSIONED_INSTALLATION: (Surface.VENUE,),
            Format.VENUE_PARTNERSHIP: (Surface.VENUE,),
            Format.FESTIVAL_PARTNERSHIP: (Surface.BROADCAST, Surface.PLATFORM, Surface.VENUE),
        }.get(creative.format, (creative.surface,))
        if creative.surface not in permitted_surfaces or (
            creative.format is Format.CHANNEL_UNDERWRITING and creative.use is not Use.UNDERWRITING
        ):
            return blocked(Decision.DENY, Code.SCOPE)
        if _stamp(now) >= _stamp(creative.window.ends_at):
            return blocked(Decision.DENY, Code.WINDOW)
        if any(row.matches(creative, brand.category) for row in snapshot.vetoes):
            return blocked(Decision.DENY, Code.VETO)
        disclosure = creative.disclosure
        if (disclosure is None or disclosure.brand_id != brand.id or disclosure.placement is not creative.surface
                or disclosure.label is Label.FUNDED_BY and creative.use is not Use.UNDERWRITING):
            return blocked(Decision.REVIEW, Code.DISCLOSURE)
        if creative.use is Use.UNDERWRITING and creative.format not in {
            Format.CHANNEL_UNDERWRITING, Format.SPONSORED_PROJECT, Format.SPONSORED_PERFORMANCE,
            Format.FESTIVAL_PARTNERSHIP, Format.VENUE_PARTNERSHIP,
        }:
            return blocked(Decision.DENY, Code.SCOPE)
        for placement in snapshot.placements:
            if placement.intersects(creative):
                if (brand.id in placement.competing_brands or placement.category in brief.exclusivity_categories
                        or placement.exclusive and placement.category == brand.category):
                    return blocked(Decision.DENY, Code.CONFLICT)
                if placement.category == brand.category or not self.prospects.current(scope, (placement.evidence,)):
                    return blocked(Decision.REVIEW, Code.ADJACENCY)
        verdict, approvals = self._approvals(scope, creative, brief, snapshot, now)
        if verdict is not Decision.ALLOW:
            return blocked(verdict, Code.DECLINED if verdict is Decision.DENY else Code.APPROVAL)
        result, code, authorizations, rights_refs = self._rights(creative, now)
        if result is not Decision.ALLOW:
            return blocked(result, code)
        refs = brand.evidence + (brief.intake, creative.programme_evidence) + tuple(
            ref for row in approvals for ref in row.evidence
        )
        try:
            unchanged = self.prospects.campaign(scope, creative.campaign_id, creative.campaign_revision) == current
        except Exception:
            unchanged = False
        if (not unchanged or not self.permitted(scope, creative) or not self._head_current(scope, snapshot)
                or not self.prospects.current(scope, refs)
                or not all(_yes(self.verify_reviewer, scope, row, creative) for row in approvals)
                or self._rights(creative, self.clock())[2] != authorizations
                or not self._head_current(scope, snapshot)):
            return blocked(Decision.REVIEW, Code.UNAVAILABLE)
        expiry = min((_time(_stamp(value)) for value in (creative.window.ends_at, brief.respond_by)))
        if _stamp(self.clock()) >= _stamp(expiry):
            return blocked(Decision.REVIEW, Code.WINDOW)
        qualified_refs = {(ref.evidence_id, ref.source_revision) for ref in refs}
        return Clearance(Decision.ALLOW, Code.CLEARED, pin, expiry, snapshot.head,
                         authorizations[0].head.fingerprint, tuple(sorted(qualified_refs | set(rights_refs))))


class LinkedKind(StrEnum):
    PROPOSAL = "proposal"
    STAGED_ITEM = "staged_item"


@dataclass(frozen=True, slots=True)
class LinkedDraft:
    id: str
    kind: LinkedKind
    creative: Creative
    receipt: Clearance

    def __post_init__(self):
        opaque_id(self.id, "linked draft")
        if (not isinstance(self.kind, LinkedKind) or not isinstance(self.creative, Creative)
                or not isinstance(self.receipt, Clearance) or self.receipt.result is not Decision.ALLOW
                or self.creative.fingerprint != self.receipt.creative_digest):
            raise ContractError("invalid linked clearance receipt")

    def to_wire(self):
        return {"schema_version": "1", "id": self.id, "kind": self.kind.value,
                "creative": self.creative.to_wire(), "receipt": self.receipt.to_wire()}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", "id", "kind", "creative", "receipt"})
        require_version(raw["schema_version"])
        return cls(raw["id"], _enum(LinkedKind, raw["kind"]), Creative.parse(raw["creative"]),
                   Clearance.parse(raw["receipt"]))


class DraftRegister:
    """Local links for parked drafts. Every read rechecks the live clearance authorities."""

    def __init__(self, clearance: ClearanceEngine):
        self.clearance = clearance
        self._links = {}
        self._lock = RLock()

    def link(self, scope, key, kind, creative):
        opaque_id(key, "linked draft")
        if not isinstance(kind, LinkedKind):
            raise ContractError("invalid linked draft kind")
        if not self.clearance.permitted(scope, creative):
            raise PermissionError("draft scope unavailable")
        receipt = self.clearance.evaluate(scope, creative)
        if receipt.result is not Decision.ALLOW:
            return {"schema_version": "1", "status": "blocked", "next_human_action": _REMEDIATION[receipt.code]}
        item = LinkedDraft(key, kind, creative, receipt)
        self._remember(scope, item)
        return self.reopen(scope, item.id)

    def _remember(self, scope, item):
        with self._lock:
            key = scope.tenant, item.id
            if (prior := self._links.get(key)) is not None and prior != item:
                raise ContractError("use a new identifier for a revised draft")
            self._links[key] = item

    def restore(self, scope, item):
        """Restore an old link only if it matches the current receipt."""
        if (not isinstance(item, LinkedDraft) or not isinstance(item.kind, LinkedKind)
                or not isinstance(item.receipt, Clearance) or item.receipt.result is not Decision.ALLOW
                or self.clearance.evaluate(scope, item.creative) != item.receipt):
            return False
        opaque_id(item.id, "linked draft")
        self._remember(scope, item)
        return self.reopen(scope, item.id)["status"] == "draft_for_human_review"

    def reopen(self, scope, key):
        opaque_id(key, "linked draft")
        with self._lock:
            item = self._links.get((scope.tenant, key))
        if item is None or not self.clearance.permitted(scope, item.creative):
            return {"schema_version": "1", "status": "unavailable"}
        clearance = self.clearance.evaluate(scope, item.creative)
        if clearance != item.receipt or clearance.result is not Decision.ALLOW:
            return {"schema_version": "1", "status": "blocked", "next_human_action": _REMEDIATION[
                clearance.code if clearance.result is not Decision.ALLOW else Code.UNAVAILABLE
            ]}
        try:
            brief_and_brand = self.clearance.prospects.campaign(
                scope, item.creative.campaign_id, item.creative.campaign_revision,
            )
        except Exception:
            brief_and_brand = None
        if brief_and_brand is None or self.clearance.evaluate(scope, item.creative) != clearance:
            return {"schema_version": "1", "status": "blocked", "next_human_action": _REMEDIATION[Code.UNAVAILABLE]}
        brief, brand = brief_and_brand
        return {
            "schema_version": "1", "status": "draft_for_human_review", "kind": item.kind.value, "id": item.id,
            "brand_id": brand.id, "brand_name": brand.name, "programme": item.creative.programme,
            "programme_revision": item.creative.programme_revision, "objective": brief.fit.objective.value,
            "format": item.creative.format.value, "use": item.creative.use.value,
            "disclosure_label": item.creative.disclosure.label.value, "window": item.creative.window.to_wire(),
            "expires_at": _stamp(clearance.expires_at),
            "citations": citations((*brand.evidence, item.creative.programme_evidence)),
        }

    def invalidate(self, scope):
        """Remove links for the authorized tenant that can no longer be reviewed."""
        with self._lock:
            rows = tuple(item for (tenant, _), item in self._links.items() if tenant == scope.tenant)
        invalid = []
        for item in rows:
            if not self.clearance.permitted(scope, item.creative):
                continue
            if self.reopen(scope, item.id).get("status") != "draft_for_human_review":
                with self._lock:
                    if self._links.get((scope.tenant, item.id)) is item:
                        del self._links[scope.tenant, item.id]
                        invalid.append(item.id)
        return tuple(sorted(invalid))
