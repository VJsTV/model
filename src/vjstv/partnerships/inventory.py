"""Private, offline advertising inventory and atomic sponsorship reservations."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from hashlib import sha256
import json
import re
import sqlite3

from ..contracts import ContractError, EvidenceRef, _wire_object, opaque_id, require_version
from ..research_ingestion import _open_private_index
from ..rights import require_instant


def _stamp(value):
    require_instant(value)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _instant(value):
    try:
        return datetime.fromisoformat(_stamp(datetime.fromisoformat(value)))
    except (ValueError, TypeError):
        raise ContractError("invalid inventory timestamp") from None


def _utc(value):
    require_instant(value)
    return value.astimezone(timezone.utc)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def fingerprint(body):
    return sha256(_json(body).encode()).hexdigest()


def _digest(value):
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{64}", value) is None:
        raise ContractError("inventory artifact requires a SHA-256 digest")


def _ids(*values):
    for value in values:
        opaque_id(value, "inventory identifier")


def _integer(value, high, minimum=1):
    if type(value) is not int or not minimum <= value <= high:
        raise ContractError("invalid inventory count or revision")


def _tuple(value, parser, limit=128):
    if not isinstance(value, list) or len(value) > limit:
        raise ContractError("invalid inventory array")
    return tuple(map(parser, value))


def _enum(kind, value):
    try:
        return kind(value)
    except (TypeError, ValueError):
        raise ContractError("invalid inventory classification") from None


def _ref(reference):
    if not isinstance(reference, EvidenceRef) or reference.reviewed is not True:
        raise ContractError("inventory requires reviewed evidence")


def _yes(check, *values):
    try:
        return check(*values) is True
    except Exception:
        return False


def citations(refs):
    return [{"evidence_id": key, "source_revision": revision}
            for key, revision in sorted({(ref.evidence_id, ref.source_revision) for ref in refs})]


class Surface(StrEnum):
    CHANNEL = "channel"
    PLATFORM = "platform"


class Placement(StrEnum):
    SPONSORED_BLOCK = "sponsored_block"
    OPENING = "opening"
    CLOSING = "closing"
    PREMIERE = "premiere"
    FESTIVAL_COVERAGE = "festival_coverage"
    PROJECT_CARD = "project_card"
    EVENT_PROMOTION = "event_promotion"
    STUDIO_PROMOTION = "studio_promotion"

    @property
    def surface(self):
        return Surface.PLATFORM if self in {self.PROJECT_CARD, self.EVENT_PROMOTION, self.STUDIO_PROMOTION} else Surface.CHANNEL


class State(StrEnum):
    AVAILABLE = "available"
    HELD = "held"
    APPROVED = "approved"
    DISPLACED = "displaced"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    DELIVERED = "delivered"


class Access(StrEnum):
    CATALOGUE = "catalogue"
    PREVIEW = "preview"
    HOLD = "hold"
    READ = "read"
    APPROVE = "approve"
    CANCEL = "cancel"
    OBSERVE = "observe"


class InventoryConflict(ContractError):
    """The inventory state or a revision no longer permits the requested operation."""


class InventoryDenied(PermissionError):
    def __init__(self):
        super().__init__("inventory scope or evidence unavailable")


@dataclass(frozen=True, slots=True)
class Scope:
    tenant: str
    actor: str

    def __post_init__(self):
        _ids(self.tenant, self.actor)


@dataclass(frozen=True, slots=True)
class Window:
    starts_at: datetime
    ends_at: datetime

    def __post_init__(self):
        object.__setattr__(self, "starts_at", _utc(self.starts_at))
        object.__setattr__(self, "ends_at", _utc(self.ends_at))
        if self.starts_at >= self.ends_at:
            raise ContractError("inventory windows must have positive duration")

    def overlaps(self, other, separation=timedelta(0)):
        gap = max(self.starts_at - other.ends_at, other.starts_at - self.ends_at)
        return gap < separation

    def covers(self, other):
        return self.starts_at <= other.starts_at and other.ends_at <= self.ends_at

    def to_wire(self):
        return {"starts_at": _stamp(self.starts_at), "ends_at": _stamp(self.ends_at)}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"starts_at", "ends_at"})
        return cls(_instant(raw["starts_at"]), _instant(raw["ends_at"]))


@dataclass(frozen=True, slots=True)
class Pool:
    surface: Surface
    location: str
    territory: str

    def __post_init__(self):
        _ids(self.location)
        if (not isinstance(self.surface, Surface) or not isinstance(self.territory, str)
                or re.fullmatch(r"[A-Z]{2}", self.territory) is None):
            raise ContractError("invalid advertising pool")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"surface", "location", "territory"})
        return cls(_enum(Surface, raw["surface"]), raw["location"], raw["territory"])


@dataclass(frozen=True, slots=True)
class BreakPolicy:
    id: str
    pool: Pool
    window: Window
    max_units: int
    max_ad_seconds: int
    separation_seconds: int
    blackouts: tuple[Window, ...]
    evidence: EvidenceRef
    excluded_categories: tuple[str, ...] = ()

    def __post_init__(self):
        _ids(self.id)
        _integer(self.max_units, 10_000)
        _integer(self.max_ad_seconds, 31_536_000, 0)
        _integer(self.separation_seconds, 86_400, 0)
        _ref(self.evidence)
        if not isinstance(self.excluded_categories, tuple) or len(self.excluded_categories) > 32:
            raise ContractError("invalid inventory category restrictions")
        _ids(*self.excluded_categories)
        if len(set(self.excluded_categories)) != len(self.excluded_categories):
            raise ContractError("duplicate excluded sponsor categories")
        object.__setattr__(self, "excluded_categories", tuple(sorted(self.excluded_categories)))
        if (not isinstance(self.pool, Pool) or not isinstance(self.window, Window)
                or not isinstance(self.blackouts, tuple) or len(self.blackouts) > 128
                or any(not isinstance(item, Window) or not self.window.covers(item) for item in self.blackouts)
                or self.pool.surface is Surface.CHANNEL and self.max_ad_seconds > (
                    self.window.ends_at - self.window.starts_at
                ).total_seconds()
                or self.pool.surface is Surface.PLATFORM and self.max_ad_seconds):
            raise ContractError("invalid placement capacity or editorial policy")

    def to_wire(self):
        wire = {**asdict(self), "window": self.window.to_wire(), "blackouts": [item.to_wire() for item in self.blackouts]}
        if self.excluded_categories:
            wire["excluded_categories"] = list(self.excluded_categories)
        else:
            wire.pop("excluded_categories")
        return wire

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__) - {"excluded_categories"}, {"excluded_categories"})
        return cls(raw["id"], Pool.parse(raw["pool"]), Window.parse(raw["window"]), raw["max_units"],
                   raw["max_ad_seconds"], raw["separation_seconds"], _tuple(raw["blackouts"], Window.parse),
                   EvidenceRef.parse(raw["evidence"]), _tuple(raw.get("excluded_categories", []), lambda item: item, 32))


@dataclass(frozen=True, slots=True)
class Slot:
    id: str
    revision: int
    pool_id: str
    placement: Placement
    edition: str
    window: Window
    capacity: int
    duration_seconds: int
    disclosure: str
    schedule_revision: str
    evidence: EvidenceRef

    def __post_init__(self):
        _ids(self.id, self.pool_id, self.edition, self.schedule_revision)
        _integer(self.revision, 999_999)
        _integer(self.capacity, 1_000)
        _integer(self.duration_seconds, 86_400, 0)
        _ref(self.evidence)
        if (not isinstance(self.placement, Placement) or not isinstance(self.window, Window)
                or self.disclosure not in {"sponsored", "paid_partnership"}
                or self.placement.surface is Surface.CHANNEL and (
                    not self.duration_seconds or self.duration_seconds * self.capacity >
                    (self.window.ends_at - self.window.starts_at).total_seconds()
                ) or self.placement.surface is Surface.PLATFORM and self.duration_seconds):
            raise ContractError("invalid sponsored placement, duration or disclosure")

    def to_wire(self):
        return {**asdict(self), "window": self.window.to_wire()}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(raw["id"], raw["revision"], raw["pool_id"], _enum(Placement, raw["placement"]), raw["edition"],
                   Window.parse(raw["window"]), raw["capacity"], raw["duration_seconds"], raw["disclosure"],
                   raw["schedule_revision"], EvidenceRef.parse(raw["evidence"]))


def _index(rows, cls, limit=10_000):
    if (not isinstance(rows, tuple) or len(rows) > limit or any(not isinstance(row, cls) for row in rows)
            or len({row.id for row in rows}) != len(rows)):
        raise ContractError("invalid or duplicate inventory records")
    return {row.id: row for row in rows}


@dataclass(frozen=True, slots=True)
class Catalogue:
    generation: int
    policies: tuple[BreakPolicy, ...]
    slots: tuple[Slot, ...]

    def __post_init__(self):
        _integer(self.generation, 2**53 - 1)
        policies = _index(self.policies, BreakPolicy)
        _index(self.slots, Slot)
        previous = {}
        for policy in sorted(self.policies, key=lambda row: row.window.starts_at):
            if policy.pool in previous and previous[policy.pool].overlaps(policy.window):
                raise ContractError("advertising policies overlap on a physical pool")
            previous[policy.pool] = policy.window
        for slot in self.slots:
            policy = policies.get(slot.pool_id)
            if (policy is None or policy.pool.surface is not slot.placement.surface
                    or not policy.window.covers(slot.window) or slot.capacity > policy.max_units):
                raise ContractError("placement exceeds its configured pool")

    def to_wire(self):
        return {"schema_version": "1", "generation": self.generation,
                "policies": [item.to_wire() for item in self.policies], "slots": [item.to_wire() for item in self.slots]}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", "generation", "policies", "slots"})
        require_version(raw["schema_version"])
        return cls(raw["generation"], _tuple(raw["policies"], BreakPolicy.parse, 10_000),
                   _tuple(raw["slots"], Slot.parse, 10_000))


@dataclass(frozen=True, slots=True)
class Campaign:
    tenant: str
    id: str
    revision: int
    digest: str
    brand: str
    category: str
    exclusivity: tuple[str, ...] = ()

    def __post_init__(self):
        _ids(self.tenant, self.id, self.brand, self.category)
        _integer(self.revision, 999_999)
        _digest(self.digest)
        if not isinstance(self.exclusivity, tuple) or len(self.exclusivity) > 32:
            raise ContractError("invalid exclusive sponsor categories")
        _ids(*self.exclusivity)
        if len(set(self.exclusivity)) != len(self.exclusivity):
            raise ContractError("duplicate exclusive categories")

    def to_wire(self):
        return {**asdict(self), "exclusivity": list(self.exclusivity)}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(raw["tenant"], raw["id"], raw["revision"], raw["digest"], raw["brand"], raw["category"],
                   _tuple(raw["exclusivity"], lambda item: item, 32))


@dataclass(frozen=True, slots=True)
class Claim:
    slot: str
    revision: int
    units: int
    creative_digest: str

    def __post_init__(self):
        _ids(self.slot)
        _integer(self.revision, 999_999)
        _integer(self.units, 1_000)
        _digest(self.creative_digest)

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(**raw)


def claim_set(claims):
    if (not isinstance(claims, tuple) or not 1 <= len(claims) <= 64
            or any(not isinstance(item, Claim) for item in claims)
            or len({row.slot for row in claims}) != len(claims)):
        raise ContractError("a bundle requires distinct revision-bound placements")
    return tuple(sorted(claims, key=lambda item: item.slot))


@dataclass(frozen=True, slots=True)
class ClearancePin:
    digest: str
    expires_at: datetime

    def __post_init__(self):
        _digest(self.digest)
        object.__setattr__(self, "expires_at", _utc(self.expires_at))


@dataclass(frozen=True, slots=True)
class Observation:
    claim: Claim
    schedule_revision: str
    evidence: EvidenceRef

    def __post_init__(self):
        _ids(self.schedule_revision)
        _ref(self.evidence)
        if not isinstance(self.claim, Claim):
            raise ContractError("verified delivery requires an exact claim")

    def to_wire(self):
        return asdict(self)


@dataclass(frozen=True, slots=True)
class _Allocation:
    campaign: Campaign
    claim: Claim
    slot: Slot
    pool: Pool


@dataclass(frozen=True, slots=True)
class Preview:
    """Authorized stock and clearance pins. The capacity function omits other campaigns."""
    generation: int
    slots: dict[str, Slot]
    policies: dict[str, BreakPolicy]
    approvals: dict[Claim, ClearancePin]
    problems: dict[str, str]
    _fits: Callable[[tuple[Claim, ...]], str | None]

    def problem(self, claims):
        return self._fits(claim_set(claims))


def _capacity(claims, existing, policies, slots, campaign):
    counts, totals, seconds = Counter(), Counter(), Counter()
    for item in existing:
        counts[item.slot.id] += item.claim.units
    for policy_id in {slots[claim.slot].pool_id for claim in claims}:
        policy = policies[policy_id]
        for item in existing:
            if item.pool == policy.pool and policy.window.overlaps(item.slot.window):
                totals[policy_id] += item.claim.units
                seconds[policy_id] += item.claim.units * item.slot.duration_seconds
    for claim in claims:
        slot = slots[claim.slot]
        policy = policies[slot.pool_id]
        if counts[slot.id] + claim.units > slot.capacity or totals[policy.id] + claim.units > policy.max_units:
            return "capacity_exhausted"
        if seconds[policy.id] + claim.units * slot.duration_seconds > policy.max_ad_seconds:
            return "ad_load_exceeded"
        for other in existing:
            if other.pool != policy.pool:
                continue
            other_policy = policies.get(other.slot.pool_id)
            separation = timedelta(seconds=max(policy.separation_seconds,
                                               other_policy.separation_seconds if other_policy else 0))
            exclusive = campaign.brand != other.campaign.brand and (
                campaign.category in other.campaign.exclusivity or other.campaign.category in campaign.exclusivity
            )
            reserved_window = other_policy.window if other_policy else other.slot.window
            if exclusive and (policy.window.overlaps(reserved_window) or slot.window.overlaps(other.slot.window, separation)):
                return "sponsor_exclusivity"
            if policy.pool.surface is Surface.CHANNEL and slot.window.overlaps(other.slot.window):
                return "channel_placement_overlap"
            if separation and slot.window.overlaps(other.slot.window, separation):
                return "placement_separation"
        counts[slot.id] += claim.units
        totals[policy.id] += claim.units
        seconds[policy.id] += claim.units * slot.duration_seconds
        # Claims selected for this bundle must also obey channel timing rules.
        existing = (*existing, _Allocation(campaign, claim, slot, policy.pool))
    return None


_SQL = """
CREATE TABLE IF NOT EXISTS sponsor_catalogue (
    singleton INTEGER PRIMARY KEY CHECK (singleton=1), body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sponsor_slot_revision (
    slot TEXT PRIMARY KEY, revision INTEGER NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sponsor_bundle (
    tenant TEXT NOT NULL, id TEXT NOT NULL, state TEXT NOT NULL, version INTEGER NOT NULL,
    actor TEXT NOT NULL, expiry TEXT NOT NULL, request TEXT NOT NULL, allocations TEXT NOT NULL, reason TEXT,
    PRIMARY KEY (tenant,id)
);
CREATE TABLE IF NOT EXISTS sponsor_event (
    sequence INTEGER PRIMARY KEY, tenant TEXT NOT NULL, bundle TEXT NOT NULL,
    version INTEGER NOT NULL, actor TEXT NOT NULL, occurred_at TEXT NOT NULL, event TEXT NOT NULL, payload TEXT NOT NULL
);
"""


class Inventory:
    """Serializes all allocations for one owner network in a private SQLite database."""

    def __init__(self, path=":memory:", *, authorize, evidence_current, clearance,
                 verify_review=lambda *_: False, verify_delivery=lambda *_: False,
                 clock=lambda: datetime.now(timezone.utc)):
        self.authorize, self.evidence_current, self.clearance = authorize, evidence_current, clearance
        self.verify_review, self.verify_delivery, self.clock = verify_review, verify_delivery, clock
        self._db = _open_private_index(path)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SQL)

    def close(self):
        self._db.close()

    @contextmanager
    def _transaction(self, *, write=False):
        self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
        except BaseException:
            self._db.rollback()
            raise
        else:
            self._db.commit()

    def _authorize(self, scope, access, campaign=None):
        if (not isinstance(scope, Scope) or campaign is not None and scope.tenant != campaign.tenant
                or not _yes(self.authorize, scope, access, campaign)):
            raise InventoryDenied()

    def _evidence(self, scope, refs):
        return all(_yes(self.evidence_current, scope, evidence) for evidence in refs)

    def _catalogue(self):
        row = self._db.execute("SELECT body FROM sponsor_catalogue WHERE singleton=1").fetchone()
        return Catalogue.parse(json.loads(row["body"])) if row is not None else Catalogue(1, (), ())

    def _row(self, scope, bundle):
        return self._db.execute("SELECT * FROM sponsor_bundle WHERE tenant=? AND id=?",
                                (scope.tenant, bundle)).fetchone()

    @staticmethod
    def _state(row, now):
        result = State(row["state"])
        return State.EXPIRED if result is State.HELD and _instant(row["expiry"]) <= now else result

    @staticmethod
    def _allocations(row):
        request = json.loads(row["request"])
        campaign = Campaign.parse(request["campaign"])
        return tuple(_Allocation(campaign, Claim.parse(body["claim"]), Slot.parse(body["slot"]),
                                 Pool.parse(body["pool"])) for body in json.loads(row["allocations"]))

    def _active(self, now):
        rows = self._db.execute("SELECT * FROM sponsor_bundle WHERE state IN ('held','approved')").fetchall()
        return tuple(row for row in rows if self._state(row, now) in {State.HELD, State.APPROVED})

    def _event(self, scope, bundle, version, now, action, payload):
        self._db.execute(
            "INSERT INTO sponsor_event (tenant,bundle,version,actor,occurred_at,event,payload) VALUES (?,?,?,?,?,?,?)",
            (scope.tenant, bundle, version, scope.actor, _stamp(now), action, _json(payload)),
        )

    def install(self, scope: Scope, catalogue: Catalogue, evidence: EvidenceRef):
        """Install an owner-reviewed inventory snapshot and flag affected bundles for review."""
        self._authorize(scope, Access.CATALOGUE)
        _ref(evidence)
        if not isinstance(catalogue, Catalogue):
            raise ContractError("invalid inventory catalogue")
        if not self._evidence(scope, (evidence, *(row.evidence for row in (*catalogue.policies, *catalogue.slots)))):
            raise InventoryDenied()
        with self._transaction(write=True):
            current = self._catalogue()
            previous_body = self._db.execute("SELECT body FROM sponsor_catalogue").fetchone()
            if previous_body is not None and catalogue.generation <= current.generation:
                if catalogue == current:
                    return ()
                raise InventoryConflict("inventory generation must advance")
            previous_policies = _index(current.policies, BreakPolicy)
            policies = _index(catalogue.policies, BreakPolicy)
            slots = _index(catalogue.slots, Slot)
            previous_slot_ids = {row.id for row in current.slots}
            for slot in catalogue.slots:
                revision = self._db.execute("SELECT revision,body FROM sponsor_slot_revision WHERE slot=?", (slot.id,)).fetchone()
                body = _json(slot.to_wire())
                if revision is not None and (
                    slot.revision < revision["revision"] or slot.revision == revision["revision"] and body != revision["body"]
                    or slot.id not in previous_slot_ids and slot.revision == revision["revision"]
                ):
                    raise InventoryConflict("placement changes and reinstatements require a new revision")
                self._db.execute("INSERT OR REPLACE INTO sponsor_slot_revision VALUES (?,?,?)",
                                 (slot.id, slot.revision, body))
            now = _utc(self.clock())
            displaced = []
            for row in self._active(now):
                reason = self._displacement(self._allocations(row), slots, previous_policies, policies)
                if reason is None:
                    continue
                version = row["version"] + 1
                self._db.execute("UPDATE sponsor_bundle SET state=?,version=?,reason=? WHERE tenant=? AND id=?",
                                 (State.DISPLACED, version, reason, row["tenant"], row["id"]))
                self._event(Scope(row["tenant"], scope.actor), row["id"], version, now, "displaced", {
                    "reason": reason, "evidence": asdict(evidence), "generation": catalogue.generation,
                })
                displaced.append((row["tenant"], row["id"]))
            self._authorize(scope, Access.CATALOGUE)
            self._db.execute("INSERT OR REPLACE INTO sponsor_catalogue VALUES (1,?)", (_json(catalogue.to_wire()),))
            return tuple(sorted(displaced))

    @staticmethod
    def _displacement(allocations, slots, previous, policies):
        for item in allocations:
            prior = previous.get(item.slot.pool_id)
            current = policies.get(item.slot.pool_id)
            if current is None or prior is None or slots.get(item.slot.id) != item.slot:
                return "placement_revised"
            if any(window.overlaps(item.slot.window) for window in current.blackouts):
                return "editorial_blackout"
            if item.campaign.category in current.excluded_categories:
                return "sponsor_category_restricted"
            if (current.pool, current.window, current.max_units, current.max_ad_seconds, current.separation_seconds) != (
                    prior.pool, prior.window, prior.max_units, prior.max_ad_seconds, prior.separation_seconds):
                return "capacity_policy_revised"
        return None

    def _clearance(self, scope, campaign, claim, slot, policy, now):
        try:
            pin = self.clearance(scope, campaign, claim, slot, policy)
        except Exception:
            return None
        return pin if isinstance(pin, ClearancePin) and pin.expires_at > now else None

    def _preview(self, scope, campaign, claims, now, *, exclude=None):
        catalogue = self._catalogue()
        slots = _index(catalogue.slots, Slot)
        policies = _index(catalogue.policies, BreakPolicy)
        delivered = self._db.execute("SELECT * FROM sponsor_bundle WHERE state='delivered'").fetchall()
        active = tuple(alloc for row in (*self._active(now), *delivered)
                       if (row["tenant"], row["id"]) != exclude for alloc in self._allocations(row))
        approvals, problems = {}, {}
        for claim in claims:
            slot = slots.get(claim.slot)
            if slot is None or slot.revision != claim.revision or not self._evidence(
                scope, (slot.evidence, policies[slot.pool_id].evidence)
            ):
                problems[claim.slot] = "placement_unavailable"
                continue
            policy = policies[slot.pool_id]
            if any(window.overlaps(slot.window) for window in policy.blackouts):
                problems[claim.slot] = "editorial_blackout"
            elif campaign.category in policy.excluded_categories:
                problems[claim.slot] = "sponsor_category_restricted"
            elif slot.window.starts_at <= now:
                problems[claim.slot] = "placement_started"
            elif (pin := self._clearance(scope, campaign, claim, slot, policy, now)) is None:
                problems[claim.slot] = "clearance_required"
            else:
                problem = _capacity((claim,), active, policies, slots, campaign)
                if problem is None:
                    approvals[claim] = pin
                else:
                    problems[claim.slot] = problem

        def fits(bundle):
            for item in bundle:
                if item not in approvals:
                    return problems.get(item.slot, "placement_unavailable")
            return _capacity(bundle, active, policies, slots, campaign)

        return Preview(catalogue.generation, {claim.slot: slots[claim.slot] for claim in approvals},
                       {slots[claim.slot].pool_id: policies[slots[claim.slot].pool_id] for claim in approvals},
                       approvals.copy(), problems.copy(), fits)

    def preview(self, scope, campaign, claims, *, own_bundle=None, proposal_digest=None):
        self._authorize(scope, Access.PREVIEW, campaign)
        claims = claim_set(claims)
        with self._transaction():
            now = _utc(self.clock())
            exclude = None
            if own_bundle is not None:
                self._authorize(scope, Access.READ, campaign)
                _ids(own_bundle)
                _digest(proposal_digest)
                row = self._row(scope, own_bundle)
                request = json.loads(row["request"]) if row is not None else {}
                if (request.get("campaign") != campaign.to_wire() or request.get("proposal_digest") != proposal_digest
                        or request.get("claims") != [asdict(item) for item in claims]
                        or self._state(row, now) not in {State.HELD, State.APPROVED}):
                    raise InventoryDenied()
                exclude = scope.tenant, own_bundle
            preview = self._preview(scope, campaign, claims, now, exclude=exclude)
        self._authorize(scope, Access.PREVIEW, campaign)
        return preview

    def _receipt(self, row, now):
        state = self._state(row, now)
        request = json.loads(row["request"])
        return {"schema_version": "1", "bundle_id": row["id"], "version": row["version"], "state": state.value,
                "hold_expires_at": row["expiry"], "generation": request["generation"],
                "proposal_digest": request["proposal_digest"], "reason": row["reason"],
                "review_required": state in {State.DISPLACED, State.CANCELLED, State.EXPIRED},
                "claims": request["claims"]}

    def reserve(self, scope, campaign, bundle, claims, expires_at, *, generation, proposal_digest=None,
                validate=None):
        self._authorize(scope, Access.HOLD, campaign)
        _ids(bundle)
        _integer(generation, 2**53 - 1)
        if proposal_digest is not None:
            _digest(proposal_digest)
            if validate is None:
                raise ContractError("a quoted package requires current proposal validation")
        ordered = claim_set(claims)
        expires_at = _utc(expires_at)
        request = {"campaign": campaign.to_wire(), "claims": [asdict(item) for item in ordered],
                   "generation": generation, "requested_expiry": _stamp(expires_at), "proposal_digest": proposal_digest}
        body = _json(request)
        with self._transaction(write=True):
            now = _utc(self.clock())
            prior = self._row(scope, bundle)
            if prior is not None:
                if prior["actor"] != scope.actor or prior["request"] != body:
                    raise InventoryConflict("reservation identifier has already been used")
                return self._receipt(prior, now)
            if expires_at <= now or expires_at > now + timedelta(days=30):
                raise InventoryConflict("invalid hold expiry")
            preview = self._preview(scope, campaign, ordered, now)
            if preview.generation != generation:
                raise InventoryConflict("inventory catalogue changed")
            if problem := preview.problem(ordered):
                raise InventoryConflict(problem)
            if validate is not None and not _yes(validate, preview):
                raise InventoryConflict("proposal no longer current")
            hold_until = min(expires_at, *(preview.slots[row.slot].window.starts_at for row in ordered),
                             *(preview.approvals[row].expires_at for row in ordered))
            allocations = [{
                "claim": asdict(item), "slot": preview.slots[item.slot].to_wire(),
                "pool": asdict(preview.policies[preview.slots[item.slot].pool_id].pool),
                "clearance": preview.approvals[item].digest,
            } for item in ordered]
            self._authorize(scope, Access.HOLD, campaign)
            self._db.execute("INSERT INTO sponsor_bundle VALUES (?,?,?,?,?,?,?,?,NULL)",
                             (scope.tenant, bundle, State.HELD, 1, scope.actor, _stamp(hold_until), body,
                              _json(allocations)))
            self._event(scope, bundle, 1, now, "held", request)
            return self._receipt(self._row(scope, bundle), now)

    def get(self, scope, campaign, bundle):
        _ids(bundle)
        self._authorize(scope, Access.READ, campaign)
        row = self._row(scope, bundle)
        if row is None or json.loads(row["request"])["campaign"] != campaign.to_wire():
            raise InventoryDenied()
        self._authorize(scope, Access.READ, campaign)
        return self._receipt(row, _utc(self.clock()))

    def change(self, scope, campaign, bundle, version, action, evidence, *, observations=(), validate=None):
        if action not in {Access.APPROVE, Access.CANCEL, Access.OBSERVE}:
            raise ContractError("unknown inventory transition")
        self._authorize(scope, action, campaign)
        _ids(bundle)
        _integer(version, 999_999)
        _ref(evidence)
        if not self._evidence(scope, (evidence,)):
            raise InventoryDenied()
        if (not isinstance(observations, tuple) or len(observations) > 64
                or any(not isinstance(item, Observation) for item in observations)
                or observations and action is not Access.OBSERVE):
            raise ContractError("invalid delivery observations")
        with self._transaction(write=True):
            now = _utc(self.clock())
            row = self._row(scope, bundle)
            if row is None or json.loads(row["request"])["campaign"] != campaign.to_wire():
                raise InventoryDenied()
            if row["version"] != version:
                raise InventoryConflict("reservation version changed")
            current = self._state(row, now)
            reason = None
            if action is Access.CANCEL and current in {State.HELD, State.APPROVED}:
                next_state, reason = State.CANCELLED, "cancelled_by_reviewer"
            elif action is Access.APPROVE and current is State.HELD and row["actor"] != scope.actor:
                request = json.loads(row["request"])
                if (request["proposal_digest"] is not None and validate is None
                        or not _yes(self.verify_review, scope, campaign, bundle, version, request["proposal_digest"],
                                    evidence)):
                    raise InventoryDenied()
                allocations = self._allocations(row)
                claims = tuple(item.claim for item in allocations)
                preview = self._preview(scope, campaign, claims, now, exclude=(scope.tenant, bundle))
                if (preview.problem(claims) or preview.generation != request["generation"]
                        or {item.slot: preview.approvals[item].digest for item in claims} !=
                        {item["claim"]["slot"]: item["clearance"] for item in json.loads(row["allocations"])}
                        or validate is not None and not _yes(validate, preview)):
                    raise InventoryConflict("reservation requires fresh review")
                next_state = State.APPROVED
            elif action is Access.OBSERVE and current is State.APPROVED:
                approval = self._db.execute(
                    "SELECT actor FROM sponsor_event WHERE tenant=? AND bundle=? AND version=? AND event='approve'",
                    (scope.tenant, bundle, version),
                ).fetchone()
                if approval is None or scope.actor in {row["actor"], approval["actor"]}:
                    raise InventoryDenied()
                allocations = self._allocations(row)
                expected = {(item.claim, item.slot.schedule_revision) for item in allocations}
                observed = {(item.claim, item.schedule_revision) for item in observations}
                if (observed != expected or len(observations) != len(expected)
                        or now < max(item.slot.window.ends_at for item in allocations)
                        or not all(self._evidence(scope, (item.evidence,)) and
                                   _yes(self.verify_delivery, scope, campaign, item) for item in observations)):
                    raise InventoryConflict("independent revision-bound delivery evidence required")
                next_state = State.DELIVERED
            else:
                raise InventoryConflict("invalid reservation transition")
            self._authorize(scope, action, campaign)
            next_version = version + 1
            self._db.execute("UPDATE sponsor_bundle SET state=?,version=?,reason=? WHERE tenant=? AND id=?",
                             (next_state, next_version, reason, scope.tenant, bundle))
            self._event(scope, bundle, next_version, now, action.value,
                        {"evidence": asdict(evidence), "observations": [item.to_wire() for item in observations]})
            return self._receipt(self._row(scope, bundle), now)
