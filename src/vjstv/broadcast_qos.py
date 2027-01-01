"""Offline viewer-side accounting for authorized broadcast observation windows."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from .broadcast import ApplyReceipt, Operation, PlaybackReport, utc
from .contracts import ContractError, opaque_id
from .media_assets import Integrity
from .media_storage import IntegrityError, copy_verified


class Layer(StrEnum):
    API = "API"
    SCHEDULER = "SCHEDULER"
    ENCODER = "ENCODER"
    INGEST = "INGEST"
    NETWORK = "NETWORK"
    PROVIDER = "PROVIDER"
    CDN = "CDN"
    STORAGE = "STORAGE"
    RECORDING = "RECORDING"
    PLAYBACK = "PLAYBACK"


class Health(StrEnum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class FrameState(StrEnum):
    PLAYABLE = "PLAYABLE"
    UNPLAYABLE = "UNPLAYABLE"
    BUFFERING = "BUFFERING"
    FROZEN = "FROZEN"
    UNKNOWN = "UNKNOWN"


class Programme(StrEnum):
    LIVE = "LIVE"
    REPLAY = "REPLAY"


@dataclass(frozen=True, slots=True)
class Interval:
    start: datetime
    end: datetime

    def __post_init__(self):
        object.__setattr__(self, "start", utc(self.start))
        object.__setattr__(self, "end", utc(self.end))
        if self.end <= self.start:
            raise ContractError("empty or inverted QoS interval")

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds()


@dataclass(frozen=True, slots=True)
class Target:
    """An eligible schedule interval, from a current rights and revision projection."""

    operation: Operation
    route: str
    applier_id: str
    interval: Interval
    programme: Programme
    expect_recording: bool = False
    expect_audio: bool = False
    application: ApplyReceipt | None = None

    def __post_init__(self):
        opaque_id(self.route, "route")
        opaque_id(self.applier_id, "applier")
        if (
            not isinstance(self.operation, Operation)
            or not isinstance(self.interval, Interval)
            or not isinstance(self.programme, Programme)
            or type(self.expect_recording) is not bool
            or type(self.expect_audio) is not bool
        ):
            raise ContractError("invalid eligible schedule target")
        applied = self.application
        if applied is not None and (
            not isinstance(applied, ApplyReceipt) or not applied.applied
            or applied.operation != self.operation or applied.applier_id != self.applier_id
            or not self.operation.issued_at <= applied.completed_at < self.operation.expires_at
            or applied.completed_at >= self.interval.end
        ):
            raise ContractError("QoS target requires an apply receipt for the exact operation")


@dataclass(frozen=True, slots=True)
class Receipt:
    evidence_id: str
    operation: Operation
    route: str
    reporter_id: str
    received_at: datetime

    def __post_init__(self):
        for value in (self.evidence_id, self.route, self.reporter_id):
            opaque_id(value, "evidence, route or reporter ID")
        if not isinstance(self.operation, Operation):
            raise ContractError("invalid QoS operation")
        object.__setattr__(self, "received_at", utc(self.received_at))

    def to_wire(self) -> dict:
        return {
            "schema_version": "1",
            "evidence_id": self.evidence_id,
            "operation": self.operation.to_wire(),
            "route": self.route,
            "reporter_id": self.reporter_id,
            "received_at": self.received_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class Startup:
    attempt_id: str
    requested_at: datetime
    first_frame_at: datetime | None = None

    def __post_init__(self):
        opaque_id(self.attempt_id, "playback attempt")
        object.__setattr__(self, "requested_at", utc(self.requested_at))
        if self.first_frame_at is not None:
            object.__setattr__(self, "first_frame_at", utc(self.first_frame_at))
            if self.first_frame_at < self.requested_at:
                raise ContractError("first frame precedes playback request")


@dataclass(frozen=True, slots=True)
class Probe:
    receipt: Receipt
    report: PlaybackReport
    buffering: bool = False
    audible: bool | None = None
    startup: Startup | None = None

    def __post_init__(self):
        if (
            not isinstance(self.receipt, Receipt)
            or not isinstance(self.report, PlaybackReport)
            or self.report.operation != self.receipt.operation
            or self.report.observer_id != self.receipt.reporter_id
            or type(self.buffering) is not bool
            or (self.buffering and self.report.playable)
            or (self.audible is not None and type(self.audible) is not bool)
            or (self.startup is not None and not isinstance(self.startup, Startup))
        ):
            raise ContractError("inconsistent independent playback receipt")
        if self.startup is not None:
            first = self.startup.first_frame_at
            if self.startup.requested_at > self.report.observed_at or (
                first is not None and (
                    self.state != FrameState.PLAYABLE
                    or not self.report.started_at <= first <= self.report.observed_at
                )
            ):
                raise ContractError("first frame must be supported by this observation")

    @property
    def interval(self) -> Interval:
        return Interval(self.report.started_at, self.report.observed_at)

    @property
    def state(self) -> FrameState:
        if self.buffering:
            return FrameState.BUFFERING
        if not self.report.playable:
            return FrameState.UNPLAYABLE
        if self.report.frames_after < self.report.frames_before:
            return FrameState.UNKNOWN
        if self.report.frames_after == self.report.frames_before:
            return FrameState.FROZEN
        return FrameState.PLAYABLE

    def to_wire(self) -> dict:
        return {
            **self.receipt.to_wire(),
            "kind": "PLAYBACK",
            "report": self.report.to_wire(),
            "buffering": self.buffering,
            "audible": self.audible,
            "startup": None if self.startup is None else {
                "attempt_id": self.startup.attempt_id,
                "requested_at": self.startup.requested_at.isoformat(),
                "first_frame_at": (
                    self.startup.first_frame_at.isoformat() if self.startup.first_frame_at else None
                ),
            },
        }


@dataclass(frozen=True, slots=True)
class Signal:
    receipt: Receipt
    layer: Layer
    observed_at: datetime
    health: Health
    reason: str
    bitrate_bps: int | None = None
    dropped_frames: int | None = None

    def __post_init__(self):
        if (
            not isinstance(self.receipt, Receipt)
            or not isinstance(self.layer, Layer)
            or self.layer in {Layer.RECORDING, Layer.PLAYBACK}
            or not isinstance(self.health, Health)
        ):
            raise ContractError("invalid component health signal")
        opaque_id(self.reason, "signal reason")
        object.__setattr__(self, "observed_at", utc(self.observed_at))
        for value in (self.bitrate_bps, self.dropped_frames):
            if value is not None and (
                self.layer != Layer.ENCODER or type(value) is not int or value < 0
            ):
                raise ContractError("encoder counters must be nonnegative integers")

    def to_wire(self) -> dict:
        return {
            **self.receipt.to_wire(),
            "kind": "SIGNAL",
            "layer": self.layer.value,
            "observed_at": self.observed_at.isoformat(),
            "health": self.health.value,
            "reason": self.reason,
            "bitrate_bps": self.bitrate_bps,
            "dropped_frames": self.dropped_frames,
        }


@dataclass(frozen=True, slots=True)
class Recording:
    """Independent check of actual continuity over a media-time-aligned window."""

    receipt: Receipt
    interval: Interval
    continuous: bool
    expected: Integrity | None = None
    checksum_verified: bool | None = None

    def __post_init__(self):
        if (
            not isinstance(self.receipt, Receipt)
            or not isinstance(self.interval, Interval)
            or type(self.continuous) is not bool
            or (self.expected is not None and not isinstance(self.expected, Integrity))
            or (self.checksum_verified is not None
                and (type(self.checksum_verified) is not bool or self.expected is None))
        ):
            raise ContractError("invalid recording continuity or integrity proof")

    def to_wire(self) -> dict:
        return {
            **self.receipt.to_wire(),
            "kind": "RECORDING",
            "started_at": self.interval.start.isoformat(),
            "observed_at": self.interval.end.isoformat(),
            "continuous": self.continuous,
            "expected": None if self.expected is None else {
                "sha256": self.expected.sha256, "bytes": self.expected.bytes,
            },
            "checksum_verified": self.checksum_verified,
        }


def verify_recording(record: Recording, source) -> Recording:
    """Check a local recording stream against its reviewed object manifest."""
    if not isinstance(record, Recording) or record.expected is None:
        raise ContractError("recording verification requires an expected object integrity pin")
    try:
        copy_verified(source, record.expected)
    except IntegrityError:
        verified = False
    except OSError:
        verified = None
    else:
        verified = True
    return Recording(record.receipt, record.interval, record.continuous, record.expected, verified)


Evidence = Probe | Signal | Recording
Admission = Callable[[Target, Receipt, Layer, datetime], bool]
_NEGATIVE_FRAMES = frozenset({FrameState.FROZEN, FrameState.UNPLAYABLE, FrameState.BUFFERING})
_TELEMETRY_LAYERS = tuple(layer for layer in Layer if layer not in {Layer.PLAYBACK, Layer.RECORDING})
_BAD_HEALTH = frozenset({Health.FAILED, Health.DEGRADED})


def _segments(window: Interval, observations: Iterable[tuple[Interval, Probe | Recording]]):
    """Sweep half-open observation boundaries, clipping every interval to eligibility."""
    events = defaultdict(list)
    events[window.start]
    events[window.end]
    for interval, record in observations:
        start, end = max(window.start, interval.start), min(window.end, interval.end)
        if start < end:
            events[start].append((record, True))
            events[end].append((record, False))
    active = {}
    points = sorted(events)
    for start, end in zip(points, points[1:]):
        for record, entered in events[start]:
            key = record.receipt.evidence_id
            if entered:
                active[key] = record
            else:
                del active[key]
        yield Interval(start, end), tuple(active.values())


def _health(signals: list[Signal], at: datetime, max_age: timedelta) -> dict[Layer, list[Signal]]:
    freshest = {}
    for signal in signals:
        if signal.receipt.received_at > at or at - signal.observed_at > max_age:
            continue
        latest = freshest.get(signal.layer, [])
        if not latest or signal.observed_at > latest[0].observed_at:
            freshest[signal.layer] = [signal]
        elif signal.observed_at == latest[0].observed_at:
            latest.append(signal)
    return freshest


def _component(rows: list[Signal]) -> Health:
    states = {row.health for row in rows}
    return next(iter(states)) if len(states) == 1 else Health.UNKNOWN


def _diagnosis(states, frames):
    storage, network, provider = (states.get(layer, Health.UNKNOWN)
                                  for layer in (Layer.STORAGE, Layer.NETWORK, Layer.PROVIDER))
    api, scheduler, encoder, ingest, cdn = (
        states.get(layer, Health.UNKNOWN)
        for layer in (Layer.API, Layer.SCHEDULER, Layer.ENCODER, Layer.INGEST, Layer.CDN)
    )
    if storage in _BAD_HEALTH and encoder in _BAD_HEALTH and ingest != Health.HEALTHY:
        return "SOURCE_STORAGE_SUSPECT", "storage", "Verify source object availability and integrity."
    if network in _BAD_HEALTH and encoder == Health.HEALTHY and provider not in _BAD_HEALTH:
        return "CONTRIBUTION_NETWORK_SUSPECT", "network", "Compare encoder output with contribution link receipts."
    if provider in _BAD_HEALTH and encoder == Health.HEALTHY and network == Health.HEALTHY:
        return "PROVIDER_SUSPECT", "provider", "Reconcile provider service and ingest evidence for this route."
    if ingest == Health.HEALTHY and cdn in _BAD_HEALTH:
        return "DELIVERY_SUSPECT", "delivery", "Inspect CDN cache and origin playback by route."
    if encoder == Health.HEALTHY and ingest in _BAD_HEALTH:
        return "INGEST_SUSPECT", "contribution", "Inspect handoff from encoder to provider ingest."
    if encoder in _BAD_HEALTH and ingest in _BAD_HEALTH and cdn != Health.HEALTHY:
        return "ENCODER_SUSPECT", "encoder", "Inspect encoder output progression and source input."
    if (
        scheduler in _BAD_HEALTH
        and encoder == Health.UNKNOWN and ingest == Health.UNKNOWN and cdn == Health.UNKNOWN
    ):
        return "SCHEDULE_SUSPECT", "scheduler", "Reconcile the desired and applied playlist revisions."
    if frames == {FrameState.FROZEN}:
        return "FROZEN_VIDEO", "playback", "Inspect decoded frame progression along the path."
    if api in _BAD_HEALTH:
        return "PLAYBACK_AND_API_FAILURE", "operations", "Investigate playback and API paths separately."
    return "PLAYBACK_INTERRUPTION", "playback", "Collect independent observations at each media handoff."


def _incident(target, interval, detected_at, symptoms, code, owner, recommendation, evidence_ids):
    return {
        "channel": target.operation.channel,
        "revision": target.operation.revision,
        "route": target.route,
        "operation_id": target.operation.operation_id,
        "code": code,
        "owner_role": owner,
        "suspected": code.endswith("_SUSPECT"),
        "failure_start_at": interval.start.isoformat(),
        "detected_at": detected_at.isoformat(),
        "restored_at": None,
        "restored_route": None,
        "restored_revision": None,
        "seconds_to_detect": (detected_at - interval.start).total_seconds(),
        "seconds_to_restore": None,
        "symptoms": sorted(symptoms),
        "recommendation": recommendation,
        "opening_evidence_ids": sorted(evidence_ids),
        "restoration_evidence_ids": [],
        "postmortem_ref": None,
        "diagnosis_updates": [],
    }


def _update_incident(active, incident, supporting, past, restore):
    """Keep unknown coverage open and resolve only with later independent evidence."""
    if incident is not None:
        if active is None:
            past.append(incident)
            return incident
        active["symptoms"] = sorted(set(active["symptoms"]) | set(incident["symptoms"]))
        previous = active["diagnosis_updates"][-1] if active["diagnosis_updates"] else active
        if incident["detected_at"] >= previous["detected_at"] and incident["code"] != previous["code"]:
            active["diagnosis_updates"].append({
                key: incident[key] for key in ("code", "owner_role", "detected_at", "opening_evidence_ids")
            })
    if active is not None and restore:
        detected = datetime.fromisoformat(active["detected_at"])
        later = [row for row in supporting if row.receipt.received_at >= detected]
        if later:
            first = min(later, key=lambda row: (row.receipt.received_at, row.receipt.evidence_id))
            confirmed = first.receipt.received_at
            active["restored_at"] = confirmed.isoformat()
            active["restored_route"] = first.receipt.route
            active["restored_revision"] = first.receipt.operation.revision
            active["seconds_to_restore"] = (confirmed - detected).total_seconds()
            active["restoration_evidence_ids"] = sorted(
                row.receipt.evidence_id for row in later if row.receipt.received_at == confirmed
            )
            return None
    return active


def _playback(target, probes, signals, max_age, active, active_audio, incidents):
    totals = Counter()
    episodes = 0
    was_buffering = False
    for interval, reports in _segments(target.interval, ((row.interval, row) for row in probes)):
        frames = {row.state for row in reports}
        playable = frames == {FrameState.PLAYABLE}
        unavailable = bool(frames) and frames <= _NEGATIVE_FRAMES
        if playable:
            totals["playable_seconds"] += interval.seconds
        elif unavailable:
            totals["unavailable_seconds"] += interval.seconds
        else:
            totals["unknown_seconds"] += interval.seconds
            reason = "unobserved" if not frames else "counter_reset" if frames == {
                FrameState.UNKNOWN
            } else "conflicting"
            totals[f"unknown_{reason}_seconds"] += interval.seconds
        buffering = frames == {FrameState.BUFFERING}
        if buffering:
            totals["buffering_seconds"] += interval.seconds
            episodes += not was_buffering
        was_buffering = buffering
        if frames == {FrameState.FROZEN}:
            totals["frozen_seconds"] += interval.seconds
        silent = (
            target.expect_audio and playable and {row.audible for row in reports} == {False}
        )
        audible = playable and {row.audible for row in reports} == {True}
        if silent:
            totals["unexpected_silent_seconds"] += interval.seconds
        incident = None
        if unavailable:
            detected = min(row.receipt.received_at for row in reports)
            diagnostics = _health(signals, detected, max_age)
            states = {layer: _component(rows) for layer, rows in diagnostics.items()}
            code, owner, recommendation = _diagnosis(states, frames)
            refs = {row.receipt.evidence_id for row in reports if row.receipt.received_at <= detected}
            refs.update(row.receipt.evidence_id for rows in diagnostics.values() for row in rows)
            incident = _incident(target, interval, detected, frames, code, owner, recommendation, refs)
        active = _update_incident(active, incident, reports, incidents, playable)
        if silent:
            detected = min(row.receipt.received_at for row in reports)
            incident = _incident(
                target, interval, detected, {"SILENT_AUDIO"}, "UNEXPECTED_SILENCE", "audio",
                "Verify the expected audio track and encoder routing.",
                (row.receipt.evidence_id for row in reports if row.receipt.received_at == detected),
            )
        else:
            incident = None
        active_audio = _update_incident(active_audio, incident, reports, incidents, audible)
    return totals, episodes, active, active_audio


def _recording(target, records, active, active_integrity, incidents):
    totals = Counter()
    if not target.expect_recording:
        return totals, active, active_integrity
    for interval, reports in _segments(target.interval, ((row.interval, row) for row in records)):
        states = {row.continuous for row in reports}
        if states == {False}:
            totals["recording_gap_seconds"] += interval.seconds
            detected = min(row.receipt.received_at for row in reports)
            incident = _incident(
                target, interval, detected, {"MISSING_RECORDING"}, "RECORDING_GAP", "recording",
                "Reconcile recorded media coverage and verify approved backups.",
                (row.receipt.evidence_id for row in reports if row.receipt.received_at == detected),
            )
        else:
            incident = None
            if states == {True}:
                totals["recording_verified_seconds"] += interval.seconds
            else:
                totals["recording_unknown_seconds"] += interval.seconds
        active = _update_incident(active, incident, reports, incidents, states == {True})
        checks = {row.checksum_verified for row in reports}
        integrity_incident = None
        if checks == {False}:
            totals["recording_corrupt_seconds"] += interval.seconds
            detected = min(row.receipt.received_at for row in reports)
            integrity_incident = _incident(
                target, interval, detected, {"CHECKSUM_MISMATCH"}, "RECORDING_INTEGRITY_FAILURE",
                "storage", "Hold the recording and verify an independently admitted backup.",
                (row.receipt.evidence_id for row in reports if row.receipt.received_at == detected),
            )
        elif checks == {True}:
            totals["recording_checksum_verified_seconds"] += interval.seconds
        else:
            totals["recording_checksum_unknown_seconds"] += interval.seconds
        active_integrity = _update_incident(
            active_integrity, integrity_incident, reports, incidents, states == {True} and checks == {True}
        )
    return totals, active, active_integrity


def _startup(target, probes):
    attempts = defaultdict(set)
    for row in probes:
        startup = row.startup
        if startup is not None and (
            target.interval.start <= startup.requested_at < target.interval.end
        ):
            attempts[row.receipt.reporter_id, startup.attempt_id].add(startup)
    delays = []
    for observations in attempts.values():
        requests = {item.requested_at for item in observations}
        first_frames = {item.first_frame_at for item in observations if item.first_frame_at is not None}
        if len(requests) == 1 and len(first_frames) == 1:
            first_frame = next(iter(first_frames))
            if first_frame <= target.interval.end:
                delays.append((first_frame - next(iter(requests))).total_seconds())
    return sorted(delays), len(attempts) - len(delays)


def _summarize(channel: str, totals: Counter, delays, pending, episodes, targets, incidents) -> dict:
    eligible, playable, unknown = (totals[f"{name}_seconds"] for name in ("eligible", "playable", "unknown"))
    return {
        "channel": channel,
        "eligible_seconds": eligible,
        "verified_playable_seconds": playable,
        "verified_unavailable_seconds": totals["unavailable_seconds"],
        "unknown_seconds": unknown,
        "unknown_breakdown_seconds": {
            name: totals[f"unknown_{name}_seconds"] for name in ("unobserved", "counter_reset", "conflicting")
        },
        "availability": playable / eligible if eligible else None,
        "coverage": (eligible - unknown) / eligible if eligible else None,
        "startup_delays_seconds": sorted(delays),
        "startup_without_verified_first_frame": pending,
        "buffer_episodes": episodes,
        "buffering_seconds": totals["buffering_seconds"],
        "frozen_seconds": totals["frozen_seconds"],
        "unexpected_silent_seconds": totals["unexpected_silent_seconds"],
        "recording_expected_seconds": totals["recording_expected_seconds"],
        "recording_gap_seconds": totals["recording_gap_seconds"],
        "recording_verified_seconds": totals["recording_verified_seconds"],
        "recording_unknown_seconds": totals["recording_unknown_seconds"],
        "recording_corrupt_seconds": totals["recording_corrupt_seconds"],
        "recording_checksum_verified_seconds": totals["recording_checksum_verified_seconds"],
        "recording_checksum_unknown_seconds": totals["recording_checksum_unknown_seconds"],
        "targets": targets,
        "incidents": incidents,
    }


def evaluate(
    targets: Iterable[Target],
    evidence: Iterable[Evidence],
    *,
    as_of: datetime,
    admit: Admission,
    max_sample: timedelta = timedelta(seconds=10),
    max_receipt_delay: timedelta = timedelta(seconds=5),
    max_signal_age: timedelta = timedelta(seconds=15),
) -> dict:
    """Recompute a historical snapshot with current admission and independent viewer proof."""
    as_of = utc(as_of)
    if any(
        not isinstance(value, timedelta) or value <= timedelta(0)
        for value in (max_sample, max_receipt_delay, max_signal_age)
    ):
        raise ContractError("QoS limits must be positive durations")
    groups = defaultdict(list)
    target_index = defaultdict(list)
    for target in targets:
        if target.interval.end > as_of:
            raise ContractError("evaluation windows must end by as_of")
        groups[target.operation.channel].append(target)
        target_index[target.operation, target.route].append(target)
    for group in groups.values():
        group.sort(key=lambda target: target.interval.start)
        if any(left.interval.end > right.interval.start for left, right in zip(group, group[1:])):
            raise ContractError("overlapping eligibility windows on one channel")

    rejected, seen, by_target = Counter(), {}, defaultdict(list)
    for record in evidence:
        if not isinstance(record, (Probe, Signal, Recording)):
            raise ContractError("unknown broadcast evidence contract")
        receipt = record.receipt
        key = receipt.evidence_id
        if key in seen:
            if seen[key] != record:
                raise ContractError("conflicting payloads share an evidence ID")
            continue
        seen[key] = record
        is_tick = isinstance(record, Signal)
        layer = record.layer if is_tick else Layer.PLAYBACK if isinstance(record, Probe) else Layer.RECORDING
        observed = record.observed_at if is_tick else record.interval.end
        candidates = target_index[receipt.operation, receipt.route]
        if not candidates:
            rejected["WRONG_ROUTE_OR_OPERATION"] += 1
        elif receipt.received_at > as_of or observed > receipt.received_at:
            rejected["FUTURE"] += 1
        elif receipt.received_at - observed > max_receipt_delay:
            rejected["STALE_RECEIPT"] += 1
        elif observed < receipt.operation.issued_at or (
            observed > receipt.operation.expires_at and not any(target.application for target in candidates)
        ):
            rejected["OUTSIDE_OPERATION"] += 1
        elif not is_tick and (
            record.interval.end - record.interval.start > max_sample
            or record.interval.start < receipt.operation.issued_at
        ):
            rejected["INVALID_OBSERVATION_WINDOW"] += 1
        else:
            matching = [
                target for target in candidates
                if (
                    target.interval.start <= observed <= target.interval.end if is_tick
                    else record.interval.start < target.interval.end and observed > target.interval.start
                )
            ]
            if not matching:
                rejected["OUTSIDE_ELIGIBILITY"] += 1
                continue
            accepted = False
            for target in matching:
                application = target.application
                if application is None and observed > receipt.operation.expires_at:
                    continue
                if not is_tick and (receipt.reporter_id == target.applier_id
                                    or application is not None and record.interval.start < application.completed_at):
                    continue
                try:
                    admitted = admit(target, receipt, layer, as_of) is True
                except Exception:
                    admitted = False
                if admitted:
                    accepted = True
                    by_target[target].append(record)
            if not accepted:
                rejected["NOT_ADMITTED"] += 1

    results = []
    for channel, group in sorted(groups.items()):
        totals, delays, pending, episodes, views, incidents = Counter(), [], 0, 0, [], []
        active_playback = active_audio = active_recording = active_integrity = None
        for target in group:
            records = by_target[target]
            probes = [record for record in records if isinstance(record, Probe)]
            signals = [record for record in records if isinstance(record, Signal)]
            recordings = [record for record in records if isinstance(record, Recording)]
            eligible = target.interval.seconds
            totals["eligible_seconds"] += eligible
            totals["recording_expected_seconds"] += eligible if target.expect_recording else 0
            playback_counts, buffers, active_playback, active_audio = _playback(
                target, probes, signals, max_signal_age, active_playback, active_audio, incidents
            )
            totals.update(playback_counts)
            episodes += buffers
            recording_counts, active_recording, active_integrity = _recording(
                target, recordings, active_recording, active_integrity, incidents
            )
            totals.update(recording_counts)
            startup, unverified = _startup(target, probes)
            delays.extend(startup)
            pending += unverified
            components = _health(signals, target.interval.end, max_signal_age)
            views.append({
                "operation_id": target.operation.operation_id,
                "revision": target.operation.revision,
                "route": target.route,
                "programme": target.programme.value,
                "eligible_from": target.interval.start.isoformat(),
                "eligible_until": target.interval.end.isoformat(),
                "verified_playable_seconds": playback_counts["playable_seconds"],
                "verified_unavailable_seconds": playback_counts["unavailable_seconds"],
                "unknown_seconds": playback_counts["unknown_seconds"],
                "components": {
                    layer.value: {
                        "health": _component(components.get(layer, [])).value,
                        "signals": [
                            row.to_wire() for row in sorted(
                                components.get(layer, []), key=lambda row: row.receipt.evidence_id
                            )
                        ],
                    }
                    for layer in _TELEMETRY_LAYERS
                },
            })
        incidents.sort(key=lambda row: (row["detected_at"], row["operation_id"], row["code"]))
        results.append(_summarize(channel, totals, delays, pending, episodes, views, incidents))
    return {
        "schema_version": "1",
        "as_of": as_of.isoformat(),
        "rejected_evidence": dict(sorted(rejected.items())),
        "channels": results,
    }
