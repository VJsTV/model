"""Offline sponsorship reconciliation over independent, revision-bound observations."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from hashlib import sha256
import json
import re

from ..contracts import ContractError, EvidenceRef, Visibility, _wire_object, opaque_id, require_version
from ..rights import require_instant


def _utc(value):
    require_instant(value)
    return value.astimezone(timezone.utc)


def _time(value):
    try:
        return _utc(datetime.fromisoformat(value))
    except (TypeError, ValueError):
        raise ContractError("timezone-aware delivery timestamp required") from None


def _ids(*values):
    for value in values:
        opaque_id(value, "delivery identifier")


def _digest(value):
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{64}", value) is None:
        raise ContractError("creative and report identities require SHA-256 digests")


def _proof(value):
    if not isinstance(value, EvidenceRef) or not value.reviewed:
        raise ContractError("delivery requires reviewed evidence")


def _count(value, high=10**12, low=0):
    if type(value) is not int or not low <= value <= high:
        raise ContractError("invalid delivery measure")


def _yes(check, *values):
    try:
        return check(*values) is True
    except Exception:
        return False


def _hash(body):
    return sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def _pin(ref):
    return ref.evidence_id, ref.source_revision


def _citations(refs):
    return [{"evidence_id": key, "source_revision": revision} for key, revision in sorted(set(refs))]


def _microseconds(delta):
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def _seconds(micros):
    seconds, fraction = divmod(micros, 1_000_000)
    return f"{seconds}.{fraction:06d}".rstrip("0").rstrip(".") if fraction else str(seconds)


class Medium(StrEnum):
    CHANNEL = "channel"
    WEBSITE = "website"


class Phase(StrEnum):
    PLANNED = "planned"
    APPLIED = "applied"
    OBSERVED = "observed"
    VERIFIED = "verified"


class Outcome(StrEnum):
    DELIVERED = "delivered"
    MISSED = "missed"
    UNKNOWN = "unknown"
    DISPUTED = "disputed"


class PlaybackState(StrEnum):
    PROGRESSING = "progressing"
    FROZEN = "frozen"
    UNPLAYABLE = "unplayable"
    OUTAGE = "outage"


@dataclass(frozen=True, slots=True)
class Scope:
    tenant: str
    campaign: str
    principal: str

    def __post_init__(self):
        _ids(self.tenant, self.campaign, self.principal)


@dataclass(frozen=True, slots=True)
class Interval:
    start: datetime
    end: datetime

    def __post_init__(self):
        object.__setattr__(self, "start", _utc(self.start))
        object.__setattr__(self, "end", _utc(self.end))
        if self.end <= self.start:
            raise ContractError("empty delivery observation")

    @property
    def micros(self):
        return _microseconds(self.end - self.start)

    def covers(self, other):
        return self.start <= other.start and other.end <= self.end

    def intersect(self, other):
        start, end = max(self.start, other.start), min(self.end, other.end)
        return Interval(start, end) if start < end else None

    def to_wire(self):
        return {"starts_at": self.start.isoformat(), "ends_at": self.end.isoformat()}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"starts_at", "ends_at"})
        return cls(_time(raw["starts_at"]), _time(raw["ends_at"]))


@dataclass(frozen=True, slots=True)
class Binding:
    tenant: str
    campaign: str
    campaign_revision: int
    obligation: str
    medium: Medium
    outlet: str
    territory: str
    schedule_revision: str
    placement: str
    asset: str

    def __post_init__(self):
        _ids(self.tenant, self.campaign, self.obligation, self.outlet, self.schedule_revision, self.placement, self.asset)
        _count(self.campaign_revision, 999999, 1)
        if not isinstance(self.medium, Medium) or not isinstance(self.territory, str) or re.fullmatch(
            r"[A-Z]{2}", self.territory
        ) is None:
            raise ContractError("invalid outlet or territory")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        try:
            return cls(**{**raw, "medium": Medium(raw["medium"])})
        except (ValueError, TypeError):
            raise ContractError("invalid obligation binding") from None


@dataclass(frozen=True, slots=True)
class Obligation:
    binding: Binding
    creative_digest: str
    window: Interval
    promised: int
    evidence: EvidenceRef

    def __post_init__(self):
        _digest(self.creative_digest)
        _proof(self.evidence)
        _count(self.promised, 10**9, 1)
        if not isinstance(self.binding, Binding) or not isinstance(self.window, Interval) or (
            self.binding.medium is Medium.CHANNEL and self.promised * 1_000_000 > self.window.micros
        ):
            raise ContractError("invalid approved sponsor obligation")

    def to_wire(self):
        return {"schema_version": "1", **asdict(self), "window": self.window.to_wire()}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__})
        require_version(raw["schema_version"])
        return cls(Binding.parse(raw["binding"]), raw["creative_digest"], Interval.parse(raw["window"]),
                   raw["promised"], EvidenceRef.parse(raw["evidence"]))


@dataclass(frozen=True, slots=True)
class AccessWindow:
    """Current authority's adjudication of when the exact creative was cleared."""
    binding: Binding
    creative_digest: str
    intervals: tuple[Interval, ...]
    evidence: EvidenceRef

    def __post_init__(self):
        _digest(self.creative_digest)
        _proof(self.evidence)
        if not isinstance(self.binding, Binding) or not isinstance(self.intervals, tuple) or len(self.intervals) > 64:
            raise ContractError("invalid historical rights window")
        if any(not isinstance(item, Interval) for item in self.intervals):
            raise ContractError("invalid historical rights interval")


@dataclass(frozen=True, slots=True)
class Apply:
    binding: Binding
    attempt: str
    publisher: str
    applied_at: datetime
    received_at: datetime
    evidence: EvidenceRef

    def __post_init__(self):
        _ids(self.attempt, self.publisher)
        object.__setattr__(self, "applied_at", _utc(self.applied_at))
        object.__setattr__(self, "received_at", _utc(self.received_at))
        _proof(self.evidence)
        if not isinstance(self.binding, Binding) or self.received_at < self.applied_at:
            raise ContractError("invalid applied revision receipt")

    def to_wire(self):
        return {"schema_version": "1", **asdict(self), "applied_at": self.applied_at.isoformat(),
                "received_at": self.received_at.isoformat()}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__})
        require_version(raw["schema_version"])
        return cls(Binding.parse(raw["binding"]), raw["attempt"], raw["publisher"], _time(raw["applied_at"]),
                   _time(raw["received_at"]), EvidenceRef.parse(raw["evidence"]))


@dataclass(frozen=True, slots=True)
class Witness:
    binding: Binding
    id: str
    observer: str
    received_at: datetime
    evidence: EvidenceRef

    def __post_init__(self):
        _ids(self.id, self.observer)
        object.__setattr__(self, "received_at", _utc(self.received_at))
        _proof(self.evidence)
        if not isinstance(self.binding, Binding):
            raise ContractError("invalid independent witness")


@dataclass(frozen=True, slots=True)
class Playback:
    witness: Witness
    attempt: str | None
    interval: Interval
    creative_digest: str | None
    state: PlaybackState

    def __post_init__(self):
        if self.attempt is not None:
            _ids(self.attempt)
        if self.creative_digest is not None:
            _digest(self.creative_digest)
        if (not isinstance(self.witness, Witness) or self.witness.binding.medium is not Medium.CHANNEL
                or not isinstance(self.interval, Interval) or self.witness.received_at < self.interval.end
                or not isinstance(self.state, PlaybackState)
                or self.state is PlaybackState.PROGRESSING and (self.creative_digest is None or self.attempt is None)
                or self.state in {PlaybackState.FROZEN, PlaybackState.UNPLAYABLE} and self.attempt is None):
            raise ContractError("invalid timed playback observation")


@dataclass(frozen=True, slots=True)
class Render:
    witness: Witness
    attempt: str
    render_id: str
    rendered_at: datetime
    creative_digest: str
    disclosure_visible: bool
    viewable: bool | None = None
    viewability_evidence: EvidenceRef | None = None

    def __post_init__(self):
        _ids(self.attempt, self.render_id)
        _digest(self.creative_digest)
        object.__setattr__(self, "rendered_at", _utc(self.rendered_at))
        if (not isinstance(self.witness, Witness) or self.witness.binding.medium is not Medium.WEBSITE
                or self.witness.received_at < self.rendered_at or type(self.disclosure_visible) is not bool
                or self.viewable is not None and type(self.viewable) is not bool
                or (self.viewable is None) != (self.viewability_evidence is None)):
            raise ContractError("invalid website render or viewability evidence")
        if self.viewability_evidence is not None:
            _proof(self.viewability_evidence)


@dataclass(frozen=True, slots=True)
class SiteCoverage:
    """Independent confirmation that the observed website log is complete for the interval."""
    witness: Witness
    interval: Interval
    render_receipt_ids: tuple[str, ...]

    def __post_init__(self):
        if (not isinstance(self.witness, Witness) or self.witness.binding.medium is not Medium.WEBSITE
                or not isinstance(self.interval, Interval) or self.witness.received_at < self.interval.end
                or not isinstance(self.render_receipt_ids, tuple) or len(self.render_receipt_ids) > 10_000):
            raise ContractError("invalid website coverage report")
        _ids(*self.render_receipt_ids)
        if len(set(self.render_receipt_ids)) != len(self.render_receipt_ids):
            raise ContractError("duplicate receipt in website manifest")
        object.__setattr__(self, "render_receipt_ids", tuple(sorted(self.render_receipt_ids)))


@dataclass(frozen=True, slots=True)
class Reach:
    """An independently measured aggregate. It is never inferred from playback or renders."""
    witness: Witness
    interval: Interval
    creative_digest: str
    unique_people: int
    methodology: str

    def __post_init__(self):
        _ids(self.methodology)
        _digest(self.creative_digest)
        _count(self.unique_people)
        if (not isinstance(self.witness, Witness) or not isinstance(self.interval, Interval)
                or self.witness.received_at < self.interval.end):
            raise ContractError("invalid measured reach aggregate")


def observation_to_wire(observation):
    """Serialize a versioned witness with the specific evidence stream shape."""
    if not isinstance(observation, (Playback, Render, SiteCoverage, Reach)):
        raise ContractError("unsupported delivery observation")
    values = asdict(observation)
    values["witness"]["received_at"] = observation.witness.received_at.isoformat()
    if isinstance(observation, Playback):
        kind = "playback"
    elif isinstance(observation, Render):
        kind = "render"
        values["rendered_at"] = observation.rendered_at.isoformat()
    elif isinstance(observation, SiteCoverage):
        kind = "site_coverage"
    elif isinstance(observation, Reach):
        kind = "reach"
    else:
        raise ContractError("unsupported delivery observation")
    if hasattr(observation, "interval"):
        values["interval"] = observation.interval.to_wire()
    if isinstance(observation, SiteCoverage):
        values["render_receipt_ids"] = list(observation.render_receipt_ids)
    return {"schema_version": "1", "kind": kind, **values}


def observation_from_wire(raw):
    """Parse independently verified snapshots without treating wire membership as admission."""
    if not isinstance(raw, dict):
        raise ContractError("invalid delivery observation")
    kind = raw.get("kind")
    if not isinstance(kind, str):
        raise ContractError("unknown delivery observation kind")
    cls = {"playback": Playback, "render": Render, "site_coverage": SiteCoverage, "reach": Reach}.get(kind)
    if cls is None:
        raise ContractError("unknown delivery observation kind")
    _wire_object(raw, {"schema_version", "kind", *cls.__dataclass_fields__})
    require_version(raw["schema_version"])
    witness = raw["witness"]
    _wire_object(witness, set(Witness.__dataclass_fields__))
    values = {key: value for key, value in raw.items() if key not in {"schema_version", "kind", "witness"}}
    values["witness"] = Witness(
        Binding.parse(witness["binding"]), witness["id"], witness["observer"], _time(witness["received_at"]),
        EvidenceRef.parse(witness["evidence"]),
    )
    if cls is Playback:
        try:
            values["state"] = PlaybackState(values["state"])
        except (ValueError, TypeError):
            raise ContractError("unsupported playback state") from None
    if cls is Render:
        values["rendered_at"] = _time(values["rendered_at"])
        if values["viewability_evidence"] is not None:
            values["viewability_evidence"] = EvidenceRef.parse(values["viewability_evidence"])
    else:
        values["interval"] = Interval.parse(values["interval"])
        if cls is SiteCoverage:
            if not isinstance(values["render_receipt_ids"], list):
                raise ContractError("invalid website export manifest")
            values["render_receipt_ids"] = tuple(values["render_receipt_ids"])
    return cls(**values)


@dataclass(frozen=True, slots=True)
class Result:
    obligation: Obligation
    phase: Phase
    outcome: Outcome
    verified: int
    confirmed_missed: int
    unknown: int
    disputed: int
    outside_clearance_micros: int
    observed_playable_micros: int
    observed_negative_micros: int
    observed_disputed_micros: int
    renders: int | None
    impressions: int | None
    viewability_measurements: int
    unique_people: int | None
    reach_methodology: str | None
    exclusions: tuple[tuple[str, int], ...]
    sources: tuple[tuple[str, str], ...]

    def to_wire(self):
        item = self.obligation
        timed = item.binding.medium is Medium.CHANNEL
        encode = _seconds if timed else lambda number: number
        return {
            "obligation_id": item.binding.obligation, "creative_digest": item.creative_digest,
            "medium": item.binding.medium.value, "outlet": item.binding.outlet, "territory": item.binding.territory,
            "schedule_revision": item.binding.schedule_revision, "placement": item.binding.placement,
            "window": item.window.to_wire(), "phase": self.phase.value, "state": self.outcome.value,
            "obligation_unit": "seconds" if timed else "page_renders", "promised": encode(
                item.promised * 1_000_000 if timed else item.promised
            ),
            "credited": encode(self.verified), "confirmed_missed": encode(self.confirmed_missed),
            "unknown": encode(self.unknown), "disputed": encode(self.disputed),
            "verified_playable_seconds": _seconds(self.observed_playable_micros) if timed else None,
            "outside_clearance_seconds": _seconds(self.outside_clearance_micros),
            "timed_coverage": {"known_negative_seconds": _seconds(self.observed_negative_micros),
                               "disputed_seconds": _seconds(self.observed_disputed_micros)} if timed else None,
            "verified_page_renders": self.renders, "measurable_impressions": self.impressions,
            "viewability_measured_renders": self.viewability_measurements,
            "measured_unique_people": self.unique_people, "reach_methodology": self.reach_methodology,
            "exclusions": dict(self.exclusions), "citations": _citations(self.sources),
        }


@dataclass(frozen=True, slots=True)
class Report:
    scope: Scope
    campaign_revision: int
    as_of: datetime
    results: tuple[Result, ...]

    def to_wire(self):
        states = {row.outcome for row in self.results}
        campaign_state = next((state for state in (Outcome.DISPUTED, Outcome.MISSED, Outcome.UNKNOWN)
                               if state in states), Outcome.DELIVERED if states else Outcome.UNKNOWN)
        return {
            "schema_version": "1", "kind": "sponsor_delivery_report", "campaign_id": self.scope.campaign,
            "campaign_revision": self.campaign_revision, "as_of": self.as_of.isoformat(), "state": campaign_state.value,
            "obligations": [row.to_wire() for row in self.results],
        }

    @property
    def fingerprint(self):
        return _hash(self.to_wire())


def _union(intervals):
    merged = []
    for item in sorted(intervals, key=lambda row: (row.start, row.end)):
        if merged and item.start <= merged[-1].end:
            merged[-1] = Interval(merged[-1].start, max(merged[-1].end, item.end))
        else:
            merged.append(item)
    return tuple(merged)


def _partition(window, tagged):
    """Sweep half-open independently admitted intervals and count each moment once."""
    events = defaultdict(Counter)
    events[window.start]
    events[window.end]
    for interval, label in tagged:
        overlap = window.intersect(interval)
        if overlap is not None:
            events[overlap.start][label] += 1
            events[overlap.end][label] -= 1
    counts, active = Counter(), Counter()
    points = sorted(events)
    for start, end in zip(points, points[1:]):
        active.update(events[start])
        duration = _microseconds(end - start)
        if active["rights"] <= 0:
            counts["outside"] += duration
        elif active["conflict"] > 0 or active["playable"] > 0 and active["negative"] > 0:
            counts["disputed"] += duration
        elif active["playable"] > 0:
            counts["verified"] += duration
        elif active["negative"] > 0:
            counts["missed"] += duration
    return counts


def _exactly_once(rows, identity, payload):
    groups = defaultdict(list)
    for row in rows:
        groups[identity(row)].append(row)
    accepted, conflicts = [], []
    for _, values in sorted(groups.items()):
        if len({payload(row) for row in values}) == 1:
            accepted.append(min(values, key=lambda row: (
                row.witness.received_at, row.witness.observer, row.witness.evidence.evidence_id
            )))
        else:
            conflicts.extend(values)
    return accepted, conflicts


def _outcome(promised, verified, missed, disputed):
    if disputed:
        return Outcome.DISPUTED
    if verified == promised:
        return Outcome.DELIVERED
    if missed:
        return Outcome.MISSED
    return Outcome.UNKNOWN


class Reconciler:
    """Compute review reports from separately authorized sources. No schedule or payment mutations."""

    def __init__(self, *, authorize: Callable, evidence_current: Callable, accepted_apply: Callable,
                 independent: Callable, access_windows: Callable, viewability: Callable,
                 audience: Callable, max_receipt_delay=timedelta(minutes=2)):
        if not isinstance(max_receipt_delay, timedelta) or not timedelta(0) < max_receipt_delay <= timedelta(days=1):
            raise ContractError("invalid receipt delay policy")
        self.authorize, self.evidence_current, self.accepted_apply = authorize, evidence_current, accepted_apply
        self.independent, self.access_windows, self.viewability, self.audience = independent, access_windows, viewability, audience
        self.max_delay = max_receipt_delay

    def _permit(self, scope, revision):
        if not isinstance(scope, Scope) or not _yes(self.authorize, scope, revision):
            raise PermissionError("sponsor delivery report scope unavailable")

    def _current(self, scope, ref):
        return _yes(self.evidence_current, scope, ref)

    def _access(self, scope, item):
        try:
            grant = self.access_windows(scope, item)
        except Exception:
            return None
        return grant if (isinstance(grant, AccessWindow) and grant.binding == item.binding
                         and grant.creative_digest == item.creative_digest and self._current(scope, grant.evidence)) else None

    def reconcile(self, scope: Scope, revision: int, obligations, applies, observations, *, as_of: datetime):
        self._permit(scope, revision)
        _count(revision, 999999, 1)
        now = _utc(as_of)
        for rows, limit, types in ((obligations, 128, Obligation), (applies, 10_000, Apply),
                                  (observations, 10_000, (Playback, Render, SiteCoverage, Reach))):
            if not isinstance(rows, tuple) or len(rows) > limit or any(not isinstance(row, types) for row in rows):
                raise ContractError("invalid reconciliation input")
        ids = set()
        placement_windows = defaultdict(list)
        for item in obligations:
            b = item.binding
            if (b.tenant, b.campaign, b.campaign_revision) != (scope.tenant, scope.campaign, revision):
                raise PermissionError("obligation belongs to another reporting scope")
            if b.obligation in ids:
                raise ContractError("duplicate sponsor obligation")
            ids.add(b.obligation)
            outlet = b.medium, b.outlet, b.territory, b.placement
            if any(row.intersect(item.window) is not None for row in placement_windows[outlet]):
                raise ContractError("one placement cannot be counted twice")
            placement_windows[outlet].append(item.window)
        applied_by = defaultdict(list)
        observed_by = defaultdict(list)
        for apply in applies:
            applied_by[apply.binding.obligation].append(apply)
        for observation in observations:
            observed_by[observation.witness.binding.obligation].append(observation)
        results = []
        for item in sorted(obligations, key=lambda row: row.binding.obligation):
            if not self._current(scope, item.evidence):
                continue
            grant = self._access(scope, item)
            applied, events = applied_by[item.binding.obligation], observed_by[item.binding.obligation]
            result = self._one(scope, item, grant, applied, events, now)
            if grant != self._access(scope, item):
                result = self._one(scope, item, None, applied, events, now)
            if self._current(scope, item.evidence):
                results.append(result)
        self._permit(scope, revision)
        return Report(scope, revision, now, tuple(results))

    def sponsor_report(
        self, scope: Scope, revision: int, recipient: str, obligations, applies, observations, *,
        as_of: datetime, authorize_recipient,
    ):
        """Reconcile current evidence and project the exact campaign to an authorized sponsor."""
        _ids(recipient)
        if not _yes(authorize_recipient, scope, revision, recipient):
            raise PermissionError("sponsor report unavailable")
        report = self.reconcile(scope, revision, obligations, applies, observations, as_of=as_of).to_wire()
        if not _yes(authorize_recipient, scope, revision, recipient):
            raise PermissionError("sponsor report unavailable")
        fields = (
            "obligation_id", "medium", "outlet", "territory", "placement", "schedule_revision", "window",
            "phase", "state", "obligation_unit", "promised", "credited", "confirmed_missed", "unknown", "disputed",
            "verified_playable_seconds", "verified_page_renders", "measurable_impressions", "measured_unique_people",
            "reach_methodology", "citations",
        )
        return {**report, "kind": "sponsor_delivery_summary",
                "obligations": [{key: row[key] for key in fields} for row in report["obligations"]]}

    def _one(self, scope, item, grant, applies, observations, now):
        result = Counter()
        sources = {_pin(item.evidence)}
        if grant is not None:
            sources.add(_pin(grant.evidence))
        allowed = _union(tuple(
            clipped for window in (grant.intervals if grant else ()) if (clipped := item.window.intersect(window))
        ))
        apply_rows = defaultdict(set)
        for row in applies:
            if row.binding != item.binding:
                result["wrong_revision_or_placement"] += 1
            elif (row.received_at > now or row.received_at - row.applied_at > self.max_delay
                  or row.applied_at >= item.window.end):
                result["late_or_future_apply"] += 1
            elif self._current(scope, row.evidence) and _yes(self.accepted_apply, scope, item, row):
                apply_rows[row.attempt].add(row)
            else:
                result["unverified_apply"] += 1
        used = {}
        for attempt, records in apply_rows.items():
            if len(records) != 1:
                result["conflicting_apply"] += 1
            else:
                used[attempt] = next(iter(records))
                sources.add(_pin(used[attempt].evidence))
        publishers = {row.publisher for row in used.values()}
        playback, renders, coverage, reach = [], [], [], []
        for row in observations:
            witness = row.witness
            end = row.rendered_at if isinstance(row, Render) else row.interval.end
            if witness.binding != item.binding:
                result["wrong_revision_or_placement"] += 1
            elif witness.received_at > now or witness.received_at - end > self.max_delay:
                result["late_or_future_observation"] += 1
            elif (witness.observer in publishers or not self._current(scope, witness.evidence)
                  or not _yes(self.independent, scope, item, row)):
                result["unverified_observer"] += 1
            elif isinstance(row, Reach):
                if (row.creative_digest == item.creative_digest and row.interval == item.window
                        and any(window.covers(row.interval) for window in allowed)
                        and witness.evidence.classification is Visibility.PUBLIC and _yes(self.audience, scope, item, row)):
                    reach.append(row)
                else:
                    result["unverified_reach"] += 1
            elif isinstance(row, SiteCoverage):
                coverage.append(row)
            elif isinstance(row, Playback) and row.attempt is None and row.state is PlaybackState.OUTAGE:
                playback.append(row)
            elif row.attempt not in used:
                result["no_accepted_apply"] += 1
            elif isinstance(row, Playback):
                playback.append(row)
            else:
                renders.append(row)
        counts = None
        render_units = None
        impression_count = None
        viewability_rows = 0
        if item.binding.medium is Medium.CHANNEL:
            counts = self._channel(item, used, playback, allowed, sources, result)
            target = item.promised * 1_000_000
            delivered = min(target, counts["verified"])
            # Unknown or disputed seconds might still meet a shorter promised runtime.
            possible = item.window.micros - counts["missed"]
            missed = max(0, target - possible)
            disputed = min(counts["disputed"], target - delivered - missed)
            known_observations = counts["observed"] > 0
        else:
            render_units, impression_count, viewability_rows, complete, conflicts = self._website(
                scope, item, used, renders, coverage, allowed, sources, result
            )
            target = item.promised
            delivered = min(target, render_units or 0)
            missed = max(0, target - delivered - conflicts) if complete else 0
            disputed = min(conflicts, target - delivered - missed)
            known_observations = render_units is not None or any(row.interval.intersect(item.window) for row in coverage)
        if not allowed:
            result["clearance_unavailable_or_expired"] += 1
        outcome = _outcome(target, delivered, missed, disputed)
        phase = (Phase.VERIFIED if delivered else Phase.OBSERVED if known_observations
                 else Phase.APPLIED if used else Phase.PLANNED)
        approved_reach = None
        methodology = None
        reach_facts = {(row.unique_people, row.methodology) for row in reach}
        if len(reach_facts) == 1 and delivered > 0:
            approved_reach, methodology = next(iter(reach_facts))
            sources.update(_pin(row.witness.evidence) for row in reach)
        elif len(reach_facts) > 1:
            result["disputed_reach_measurement"] += len(reach)
        return Result(
            item, phase, outcome, delivered, missed, target - delivered - missed - disputed, disputed,
            item.window.micros - sum(row.micros for row in allowed), counts["verified"] if counts else 0,
            counts["missed"] if counts else 0, counts["disputed"] if counts else 0, render_units, impression_count, viewability_rows, approved_reach, methodology,
            tuple(sorted(result.items())), tuple(sorted(sources)),
        )

    @staticmethod
    def _channel(item, applies, observations, allowed, sources, result):
        tags = [(row, "rights") for row in allowed]

        def payload(row):
            return row.attempt, row.interval, row.creative_digest, row.state

        rows, conflict = _exactly_once(observations, lambda row: (row.witness.observer, row.witness.id), payload)
        if conflict:
            result["conflicting_playback_receipts"] += len(conflict)
        conflicts = set(conflict)
        for row in (*rows, *conflict):
            start = row.interval.start if row.attempt is None else max(row.interval.start, applies[row.attempt].applied_at)
            if start >= row.interval.end:
                result["observation_precedes_apply"] += 1
                continue
            interval = Interval(start, row.interval.end)
            if interval.intersect(item.window) is None:
                result["outside_obligation"] += 1
                continue
            sources.add(_pin(row.witness.evidence))
            if row in conflicts:
                status = "conflict"
            elif row.state is not PlaybackState.PROGRESSING:
                result[row.state.value] += 1
                status = "negative"
            elif row.creative_digest != item.creative_digest:
                result["incorrect_creative"] += 1
                status = "negative"
            else:
                status = "playable"
            if not any(window.covers(interval) for window in allowed):
                result["outside_or_partial_clearance"] += 1
            tags.append((interval, status))
        counts = _partition(item.window, tags)
        counts["observed"] = len(tags) - len(allowed)
        return counts

    def _website(self, scope, item, applies, observations, coverage, allowed, sources, result):
        eligible = []
        for row in observations:
            if (not item.window.start <= row.rendered_at < item.window.end
                    or not any(window.start <= row.rendered_at < window.end for window in allowed)
                    or row.rendered_at < applies[row.attempt].applied_at):
                result["outside_obligation_or_clearance"] += 1
            else:
                eligible.append(row)

        def payload(row):
            return row.attempt, row.rendered_at, row.creative_digest, row.disclosure_visible

        rows, conflicts = _exactly_once(eligible, lambda row: row.render_id, payload)
        conflict_ids = {row.render_id for row in conflicts}
        if conflicts:
            result["conflicting_website_renders"] += len(conflict_ids)
            sources.update(_pin(row.witness.evidence) for row in conflicts)
        # Multiple monitors can attest the same render. Resolve viewability separately.
        viewability_by_render = defaultdict(set)
        for row in eligible:
            if (row.render_id not in conflict_ids and row.viewability_evidence is not None
                    and self._current(scope, row.viewability_evidence)):
                viewability_by_render[row.render_id].add(row)
        verified, measured, impressions = 0, 0, 0
        for row in rows:
            sources.add(_pin(row.witness.evidence))
            if row.creative_digest != item.creative_digest:
                result["incorrect_creative"] += 1
                continue
            if not row.disclosure_visible:
                result["missing_sponsorship_label"] += 1
                continue
            verified += 1
            accepted = tuple(item_row for item_row in viewability_by_render[row.render_id]
                             if _yes(self.viewability, scope, item, item_row))
            values = {row.viewable for row in accepted}
            if len(values) == 1:
                measured += 1
                impressions += (True in values)
                sources.update(_pin(row.viewability_evidence) for row in accepted)
            elif len(values) > 1:
                result["conflicting_viewability"] += 1
        coverage_rows, coverage_conflicts = _exactly_once(
            coverage, lambda row: (row.witness.observer, row.witness.id),
            lambda row: (row.interval, row.render_receipt_ids),
        )
        if coverage_conflicts:
            result["conflicting_website_exports"] += len(coverage_conflicts)
        closed_windows = []
        for row in coverage_rows:
            observed = {event.witness.id for event in observations if (
                row.interval.start <= event.rendered_at < row.interval.end
            )}
            if observed == set(row.render_receipt_ids):
                closed_windows.append(row)
            else:
                result["website_export_manifest_incomplete"] += 1
        coverage_windows = _union(tuple(row.interval for row in closed_windows))
        complete = (any(window.covers(item.window) for window in coverage_windows)
                    and any(window.covers(item.window) for window in allowed))
        if complete:
            sources.update(_pin(row.witness.evidence) for row in closed_windows if row.interval.intersect(item.window))
        return verified if eligible or complete else None, impressions if measured else None, measured, complete, len(conflict_ids)
