"""Offline credential metadata, least-privilege machine policy and incident classification."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
import re

from .contracts import ContractError, opaque_id

_LABEL = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_PEER_LIFETIME = timedelta(minutes=5)


def require_instant(value: datetime) -> None:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ContractError("timezone-aware instant required")


def _label(value: str) -> None:
    if not isinstance(value, str) or not _LABEL.fullmatch(value):
        raise ContractError("invalid security identifier")


class Zone(StrEnum):
    MODEL = "model"
    WEBSITE = "website"
    BUILDER = "builder"
    DISTRIBUTION = "distribution"
    RELEASE_APPROVAL = "release_approval"
    RELEASE_GATE = "release_gate"
    SCHEDULER = "scheduler"
    HOST_SUPERVISOR = "host_supervisor"
    ENCODER = "encoder"
    MEDIA_WORKER = "media_worker"
    INSTALLATION_OBSERVER = "installation_observer"
    PLAYBACK_OBSERVER = "playback_observer"
    OWNER_CONSOLE = "owner_console"
    STREAM_PROVIDER = "stream_provider"


class CredentialKind(StrEnum):
    MACHINE = "machine"
    RELEASE_SIGNING = "release_signing"
    STREAM_INGEST = "stream_ingest"
    DEPLOYMENT = "deployment"
    GITHUB = "github"
    MAIL = "mail"
    BILLING = "billing"


class CredentialState(StrEnum):
    ACTIVE = "active"
    REVOKED = "revoked"
    UNVERIFIED = "unverified"


@dataclass(frozen=True, slots=True)
class CredentialMetadata:
    credential_id: str
    principal: str
    custodian: str
    zone: Zone
    kind: CredentialKind
    state: CredentialState
    issued_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        for value in (self.credential_id, self.principal, self.custodian):
            _label(value)
        require_instant(self.issued_at)
        require_instant(self.expires_at)
        if (self.issued_at >= self.expires_at or not isinstance(self.zone, Zone)
                or not isinstance(self.kind, CredentialKind) or not isinstance(self.state, CredentialState)):
            raise ContractError("invalid credential metadata")

    @classmethod
    def parse(cls, raw: Mapping) -> CredentialMetadata:
        if (not isinstance(raw, Mapping) or raw.keys() != {
            "schema_version", "credential_id", "principal", "custodian", "zone", "kind",
            "state", "issued_at", "expires_at",
        } or raw["schema_version"] != "1"):
            raise ContractError("invalid credential metadata fields")
        try:
            return cls(raw["credential_id"], raw["principal"], raw["custodian"], Zone(raw["zone"]),
                       CredentialKind(raw["kind"]), CredentialState(raw["state"]),
                       datetime.fromisoformat(raw["issued_at"]), datetime.fromisoformat(raw["expires_at"]))
        except (ValueError, TypeError):
            raise ContractError("invalid credential metadata") from None

    def active_at(self, now: datetime) -> bool:
        require_instant(now)
        return self.state is CredentialState.ACTIVE and self.issued_at <= now < self.expires_at


class CredentialInventory:
    """Owner-supplied snapshot. Public summaries expose counts only."""

    def __init__(self, credentials: Iterable[CredentialMetadata]):
        self._records: dict[str, CredentialMetadata] = {}
        for record in credentials:
            if not isinstance(record, CredentialMetadata) or record.credential_id in self._records:
                raise ContractError("invalid or duplicate credential metadata")
            self._records[record.credential_id] = record

    def get(self, credential_id: str) -> CredentialMetadata | None:
        return self._records.get(credential_id)

    def summary(self) -> dict:
        return {"schema_version": "1", "counts": dict(sorted(Counter(
            f"{item.kind.value}.{item.state.value}" for item in self._records.values()
        ).items()))}


class RotationStep(StrEnum):
    REVOKED = "revoked"
    REPLACEMENT_INSTALLED = "replacement_installed"
    CONFIGURATION_VERIFIED = "configuration_verified"
    RESIDUAL_COPIES_REVIEWED = "residual_copies_reviewed"


class ResidualDisposition(StrEnum):
    OPEN = "open"
    CONTAINED = "contained"


@dataclass(frozen=True, slots=True)
class RotationAttestation:
    old_id: str
    replacement_id: str
    step: RotationStep
    actor: str
    evidence_id: str
    observed_at: datetime
    residual_disposition: ResidualDisposition | None = None

    def __post_init__(self) -> None:
        for value in (self.old_id, self.replacement_id, self.actor, self.evidence_id):
            _label(value)
        require_instant(self.observed_at)
        if self.old_id == self.replacement_id or not isinstance(self.step, RotationStep):
            raise ContractError("invalid rotation attestation")
        if self.step is RotationStep.RESIDUAL_COPIES_REVIEWED:
            if not isinstance(self.residual_disposition, ResidualDisposition):
                raise ContractError("residual review requires a disposition")
        elif self.residual_disposition is not None:
            raise ContractError("unexpected residual disposition")


@dataclass(frozen=True, slots=True)
class RotationRecord:
    old_id: str
    replacement_id: str
    reported_at: datetime
    attestations: tuple[RotationAttestation, ...] = ()
    exposure_started_at: datetime | None = None
    exposure_ended_at: datetime | None = None
    historical_text_removed: bool = False

    def __post_init__(self) -> None:
        _label(self.old_id)
        _label(self.replacement_id)
        require_instant(self.reported_at)
        for value in (self.exposure_started_at, self.exposure_ended_at):
            if value is not None:
                require_instant(value)
        if (self.old_id == self.replacement_id or type(self.historical_text_removed) is not bool
                or not isinstance(self.attestations, tuple)
                or not all(isinstance(item, RotationAttestation) for item in self.attestations)
                or len({item.step for item in self.attestations}) != len(self.attestations)
                or len({item.evidence_id for item in self.attestations}) != len(self.attestations)):
            raise ContractError("invalid rotation record")
        if (self.exposure_started_at is not None and self.exposure_ended_at is not None
                and self.exposure_started_at > self.exposure_ended_at):
            raise ContractError("invalid exposure window")

    def to_wire(self) -> dict:
        """Serialize metadata for the restricted owner incident store."""
        body = asdict(self)
        for key in ("reported_at", "exposure_started_at", "exposure_ended_at"):
            value = body[key]
            body[key] = value.isoformat() if value is not None else None
        body["attestations"] = [
            {**item, "observed_at": item["observed_at"].isoformat()} for item in body["attestations"]
        ]
        return {"schema_version": "1", **body}

    @classmethod
    def parse(cls, raw: Mapping) -> RotationRecord:
        if (not isinstance(raw, Mapping) or raw.keys() != {
            "schema_version", "old_id", "replacement_id", "reported_at", "attestations",
            "exposure_started_at", "exposure_ended_at", "historical_text_removed",
        } or raw["schema_version"] != "1"):
            raise ContractError("invalid rotation record fields")
        proofs = raw["attestations"]
        if not isinstance(proofs, list) or len(proofs) > len(RotationStep):
            raise ContractError("invalid rotation attestations")
        attestations = []
        try:
            for item in proofs:
                if not isinstance(item, Mapping) or item.keys() != {
                    "old_id", "replacement_id", "step", "actor", "evidence_id", "observed_at", "residual_disposition",
                }:
                    raise ContractError("invalid rotation attestation fields")
                attestations.append(RotationAttestation(
                    item["old_id"], item["replacement_id"], RotationStep(item["step"]), item["actor"],
                    item["evidence_id"], datetime.fromisoformat(item["observed_at"]),
                    ResidualDisposition(item["residual_disposition"]) if item["residual_disposition"] is not None else None,
                ))
            start = raw["exposure_started_at"]
            end = raw["exposure_ended_at"]
            return cls(raw["old_id"], raw["replacement_id"], datetime.fromisoformat(raw["reported_at"]),
                       tuple(attestations), datetime.fromisoformat(start) if start is not None else None,
                       datetime.fromisoformat(end) if end is not None else None, raw["historical_text_removed"])
        except (ValueError, TypeError):
            raise ContractError("invalid rotation record") from None


class RotationStatus(StrEnum):
    UNVERIFIED = "unverified"
    ROTATED = "rotated"
    CLEARED = "cleared"


def verify_rotation(record: RotationRecord, inventory: CredentialInventory, *,
                    reviewers: frozenset[str], verify_attestation: Callable[[RotationAttestation], bool],
                    now: datetime) -> RotationStatus:
    require_instant(now)
    old, new = inventory.get(record.old_id), inventory.get(record.replacement_id)
    if (old is None or new is None or old.state is not CredentialState.REVOKED or not new.active_at(now)
            or (old.principal, old.custodian, old.zone, old.kind) != (new.principal, new.custodian, new.zone, new.kind)
            or new.issued_at < old.issued_at):
        return RotationStatus.UNVERIFIED
    accepted: dict[RotationStep, datetime] = {}
    for item in record.attestations:
        if ((item.old_id, item.replacement_id) != (record.old_id, record.replacement_id)
                or not record.reported_at <= item.observed_at <= now):
            continue
        owner_step = item.step in {RotationStep.REVOKED, RotationStep.REPLACEMENT_INSTALLED}
        eligible = item.actor == old.custodian if owner_step else (
            item.actor != old.custodian and item.actor in reviewers
        )
        if eligible:
            try:
                if (verify_attestation(item) is True and item.residual_disposition is not ResidualDisposition.OPEN):
                    accepted[item.step] = item.observed_at
            except Exception:
                return RotationStatus.UNVERIFIED
    revoked_at = accepted.get(RotationStep.REVOKED)
    replaced_at = accepted.get(RotationStep.REPLACEMENT_INSTALLED)
    if revoked_at is None or replaced_at is None or replaced_at < new.issued_at:
        return RotationStatus.UNVERIFIED
    configured = accepted.get(RotationStep.CONFIGURATION_VERIFIED)
    residual = accepted.get(RotationStep.RESIDUAL_COPIES_REVIEWED)
    if (configured is None or configured < max(revoked_at, replaced_at) or residual is None
            or residual < revoked_at or record.exposure_started_at is None
            or record.exposure_ended_at is None or record.exposure_ended_at > revoked_at):
        return RotationStatus.ROTATED
    return RotationStatus.CLEARED


class Action(StrEnum):
    SUBMIT_ARTIFACT = "submit_artifact"
    READ_APPROVED_ARTIFACT = "read_approved_artifact"
    PROPOSE_RELEASE = "propose_release"
    REQUEST_CHANNEL_APPLY = "request_channel_apply"
    REPORT_SCHEDULER_STATUS = "report_scheduler_status"
    STAGE_RELEASE = "stage_release"
    AUTHORIZE_ACTIVATION = "authorize_activation"
    STAGE_ROLLBACK = "stage_rollback"
    ATTEST_INSTALLATION = "attest_installation"
    ATTEST_PLAYBACK = "attest_playback"


_EDGES = {
    Action.SUBMIT_ARTIFACT: (Zone.BUILDER, Zone.DISTRIBUTION),
    Action.READ_APPROVED_ARTIFACT: (Zone.HOST_SUPERVISOR, Zone.DISTRIBUTION),
    Action.PROPOSE_RELEASE: (Zone.MODEL, Zone.RELEASE_APPROVAL),
    Action.REQUEST_CHANNEL_APPLY: (Zone.SCHEDULER, Zone.HOST_SUPERVISOR),
    Action.REPORT_SCHEDULER_STATUS: (Zone.SCHEDULER, Zone.WEBSITE),
    Action.STAGE_RELEASE: (Zone.HOST_SUPERVISOR, Zone.RELEASE_GATE),
    Action.AUTHORIZE_ACTIVATION: (Zone.HOST_SUPERVISOR, Zone.RELEASE_GATE),
    Action.STAGE_ROLLBACK: (Zone.OWNER_CONSOLE, Zone.RELEASE_GATE),
    Action.ATTEST_INSTALLATION: (Zone.INSTALLATION_OBSERVER, Zone.RELEASE_GATE),
    Action.ATTEST_PLAYBACK: (Zone.PLAYBACK_OBSERVER, Zone.RELEASE_GATE),
}


@dataclass(frozen=True, slots=True)
class MachineScope:
    credential_id: str
    action: Action
    channel: str

    def __post_init__(self) -> None:
        _label(self.credential_id)
        opaque_id(self.channel, "channel")
        if not isinstance(self.action, Action):
            raise ContractError("invalid machine action")


@dataclass(frozen=True, slots=True)
class AuthenticatedPeer:
    """Claims from the owner-controlled transport authentication adapter."""

    credential_id: str
    principal: str
    audience: Zone
    issued_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        _label(self.credential_id)
        _label(self.principal)
        require_instant(self.issued_at)
        require_instant(self.expires_at)
        if not isinstance(self.audience, Zone) or not timedelta(0) < self.expires_at - self.issued_at <= _PEER_LIFETIME:
            raise ContractError("invalid authenticated peer lifetime or audience")


class MachinePolicy:
    def __init__(self, inventory: CredentialInventory, scopes: Iterable[MachineScope]):
        self.inventory = inventory
        self._scopes = frozenset(scopes)
        for scope in self._scopes:
            if not isinstance(scope, MachineScope):
                raise ContractError("invalid machine scope")
            credential = inventory.get(scope.credential_id)
            if (credential is None or credential.kind is not CredentialKind.MACHINE
                    or credential.zone is not _EDGES[scope.action][0]):
                raise ContractError("machine scope crosses a prohibited boundary")

    def permits(self, peer: AuthenticatedPeer, action: Action, channel: str, now: datetime) -> bool:
        require_instant(now)
        opaque_id(channel, "channel")
        if (not isinstance(peer, AuthenticatedPeer) or not isinstance(action, Action)
                or not peer.issued_at <= now < peer.expires_at or peer.audience is not _EDGES[action][1]):
            return False
        credential = self.inventory.get(peer.credential_id)
        return bool(credential and credential.active_at(now) and credential.principal == peer.principal
                    and credential.issued_at <= peer.issued_at
                    and MachineScope(peer.credential_id, action, channel) in self._scopes)


@dataclass(frozen=True, slots=True)
class WorkloadBoundary:
    zone: Zone
    isolation_domain: str
    non_root: bool
    privileged: bool
    host_admin_access: bool
    read_only_media: bool
    resource_limits: bool
    egress: frozenset[Zone]
    credential_kinds: frozenset[CredentialKind]

    def __post_init__(self) -> None:
        _label(self.isolation_domain)
        flags = (self.non_root, self.privileged, self.host_admin_access, self.read_only_media, self.resource_limits)
        if (not isinstance(self.zone, Zone) or not all(type(flag) is bool for flag in flags)
                or not isinstance(self.egress, frozenset) or not all(isinstance(x, Zone) for x in self.egress)
                or not isinstance(self.credential_kinds, frozenset)
                or not all(isinstance(x, CredentialKind) for x in self.credential_kinds)):
            raise ContractError("invalid workload boundary")


def isolation_violations(encoder: WorkloadBoundary, media_worker: WorkloadBoundary) -> tuple[str, ...]:
    if encoder.zone is not Zone.ENCODER or media_worker.zone is not Zone.MEDIA_WORKER:
        raise ContractError("invalid isolation workload roles")
    violations = []
    if encoder.isolation_domain == media_worker.isolation_domain:
        violations.append("shared_isolation_domain")
    for workload, allowed_egress, allowed_credentials in (
        (encoder, {Zone.STREAM_PROVIDER}, {CredentialKind.STREAM_INGEST}),
        (media_worker, set(), set()),
    ):
        if (workload.privileged or workload.host_admin_access or not workload.non_root
                or not workload.read_only_media or not workload.resource_limits
                or workload.egress - allowed_egress or workload.credential_kinds - allowed_credentials):
            violations.append(f"{workload.zone.value}_boundary_violation")
    return tuple(violations)


class SecurityEvent(StrEnum):
    INVALID_RELEASE = "invalid_release"
    REPLAY_BLOCKED = "replay_blocked"
    CREDENTIAL_REVOKED = "credential_revoked"
    UNAUTHORIZED_OPERATION = "unauthorized_operation"
    DEPLOYMENT_MISMATCH = "deployment_mismatch"
    VERIFICATION_UNAVAILABLE = "verification_unavailable"
    PLAYBACK_UNAVAILABLE = "playback_unavailable"


_EVENT_RESPONSE = {
    SecurityEvent.INVALID_RELEASE: ("high", "release_owner", "hold_candidate"),
    SecurityEvent.REPLAY_BLOCKED: ("high", "release_owner", "reconcile_release_ledger"),
    SecurityEvent.CREDENTIAL_REVOKED: ("critical", "credential_custodian", "review_credential_containment"),
    SecurityEvent.UNAUTHORIZED_OPERATION: ("high", "broadcast_owner", "review_machine_scope"),
    SecurityEvent.DEPLOYMENT_MISMATCH: ("critical", "broadcast_owner", "hold_and_review_rollback"),
    SecurityEvent.VERIFICATION_UNAVAILABLE: ("high", "independent_verifier", "hold_candidate"),
    SecurityEvent.PLAYBACK_UNAVAILABLE: ("high", "broadcast_owner", "verify_playback_or_review_rollback"),
}


def classify_event(event: SecurityEvent) -> dict:
    """Construct an allowlisted incident summary without payloads or identity values."""
    if not isinstance(event, SecurityEvent):
        raise ContractError("unknown security event")
    severity, owner, response = _EVENT_RESPONSE[event]
    return {"schema_version": "1", "event": event.value, "severity": severity,
            "owner_role": owner, "response": response}
