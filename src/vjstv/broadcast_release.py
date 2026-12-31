"""Persistent offline release ledger with separately authenticated rollout evidence."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import sqlite3

from .broadcast_security import (
    Action, AuthenticatedPeer, CredentialKind, CredentialState, MachinePolicy, SecurityEvent, Zone, require_instant,
)
from .contracts import ContractError, opaque_id
from .release_policy import MAX_REVISION, ReleaseManifestV2, SignatureVerifier, require_digest, signature_valid

_MAX_OBSERVATION_AGE = timedelta(minutes=2)
_CHECKPOINT_SUCCESSORS = {
    "staged": {"staged", "activation_authorized", "verified", "failed"},
    "activation_authorized": {"activation_authorized", "verified", "failed"},
    "verified": {"verified"},
    "failed": {"failed"},
}


def _revision(value: int) -> None:
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise ContractError("invalid release revision")


@dataclass(frozen=True, slots=True)
class ReleaseCheckpoint:
    revision: int
    manifest_digest: str
    state: str

    def __post_init__(self) -> None:
        _revision(self.revision)
        require_digest(self.manifest_digest)
        if not isinstance(self.state, str) or self.state not in _CHECKPOINT_SUCCESSORS:
            raise ContractError("invalid release checkpoint state")


@dataclass(frozen=True, slots=True)
class ReleaseRules:
    channel: str
    host_group: str
    epoch: int
    signer_id: str
    grant_revision: str
    approved_artifacts: frozenset[tuple[str, str]]
    expires_at: datetime
    checkpoint: ReleaseCheckpoint | None = None

    def __post_init__(self) -> None:
        opaque_id(self.channel, "channel")
        opaque_id(self.host_group, "host_group")
        opaque_id(self.signer_id, "signer_id")
        opaque_id(self.grant_revision, "grant_revision")
        _revision(self.epoch)
        require_instant(self.expires_at)
        if self.checkpoint is not None and not isinstance(self.checkpoint, ReleaseCheckpoint):
            raise ContractError("invalid trusted release checkpoint")
        if not isinstance(self.approved_artifacts, frozenset) or len(self.approved_artifacts) > 1024:
            raise ContractError("invalid approved artifact set")
        for pair in self.approved_artifacts:
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ContractError("invalid approved artifact pair")
            for digest in pair:
                require_digest(digest)


@dataclass(frozen=True, slots=True)
class InstallationEvidence:
    evidence_id: str
    revision: int
    manifest_digest: str
    image_digest: str
    playlist_digest: str
    observed_at: datetime

    def __post_init__(self) -> None:
        opaque_id(self.evidence_id, "installation evidence ID")
        _revision(self.revision)
        for value in (self.manifest_digest, self.image_digest, self.playlist_digest):
            require_digest(value)
        require_instant(self.observed_at)


@dataclass(frozen=True, slots=True)
class PlaybackEvidence:
    evidence_id: str
    revision: int
    manifest_digest: str
    started_at: datetime
    observed_at: datetime
    frames_before: int
    frames_after: int

    def __post_init__(self) -> None:
        opaque_id(self.evidence_id, "playback evidence ID")
        _revision(self.revision)
        require_digest(self.manifest_digest)
        require_instant(self.started_at)
        require_instant(self.observed_at)
        if (self.started_at >= self.observed_at
                or any(type(n) is not int or not 0 <= n <= MAX_REVISION for n in (self.frames_before, self.frames_after))):
            raise ContractError("invalid playback observation window or frame counts")


@dataclass(frozen=True, slots=True)
class GateDecision:
    allowed: bool
    code: str
    event: SecurityEvent | None = None


class ReleaseGate:
    """One host group and channel per trusted local ledger. All operations are decisions only."""

    def __init__(self, path: str | Path, *, channel: str, host_group: str,
                 verifier: SignatureVerifier | None):
        self.channel = opaque_id(channel, "channel")
        self.host_group = opaque_id(host_group, "host_group")
        self._verifier = verifier
        self._db = sqlite3.connect(path)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS release_scope (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1),
                    channel TEXT NOT NULL, host_group TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS broadcast_release (
                    revision INTEGER PRIMARY KEY, epoch INTEGER NOT NULL, manifest BLOB NOT NULL,
                    manifest_digest TEXT NOT NULL UNIQUE, signature BLOB NOT NULL,
                    state TEXT NOT NULL, staged_by TEXT NOT NULL, staged_at TEXT NOT NULL,
                    activation_by TEXT, activation_at TEXT, failure TEXT,
                    installation_id TEXT UNIQUE, installation_by TEXT, installed_at TEXT,
                    observed_image_digest TEXT, observed_playlist_digest TEXT,
                    playback_id TEXT UNIQUE, playback_by TEXT, playback_started_at TEXT, playback_observed_at TEXT,
                    frames_before INTEGER, frames_after INTEGER
                );
            """)
            with self._transaction():
                self._db.execute("INSERT OR IGNORE INTO release_scope VALUES (1, ?, ?)", (channel, host_group))
                scope = self._db.execute("SELECT channel, host_group FROM release_scope").fetchone()
                if tuple(scope) != (channel, host_group):
                    raise ContractError("release ledger belongs to a different scope")
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _transaction(self):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise

    def _latest(self) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM broadcast_release ORDER BY revision DESC LIMIT 1").fetchone()

    def _stored_manifest(self, row: sqlite3.Row) -> ReleaseManifestV2 | None:
        """Check storage identity before using data from the private release ledger."""
        try:
            payload = row["manifest"]
            if not isinstance(payload, bytes) or sha256(payload).hexdigest() != row["manifest_digest"]:
                return None
            manifest = ReleaseManifestV2.parse(payload)
            if (manifest.channel, manifest.host_group, manifest.revision, manifest.epoch) != (
                self.channel, self.host_group, row["revision"], row["epoch"]
            ) or row["state"] not in _CHECKPOINT_SUCCESSORS:
                return None
            return manifest
        except (ValueError, KeyError, TypeError):
            return None

    @staticmethod
    def _ledger_unavailable() -> GateDecision:
        return GateDecision(False, "release_ledger_inconsistent", SecurityEvent.VERIFICATION_UNAVAILABLE)

    def checkpoint(self) -> ReleaseCheckpoint | None:
        """Return the latest phase for retention by the independent checkpoint authority."""
        row = self._latest()
        if row is None:
            return None
        if self._stored_manifest(row) is None:
            raise ContractError("release checkpoint cannot be issued from an invalid ledger")
        return ReleaseCheckpoint(row["revision"], row["manifest_digest"], row["state"])

    def last_verified_revision(self) -> int | None:
        """Return historical verification, which may have since lost current approvals."""
        row = self._db.execute("SELECT MAX(revision) FROM broadcast_release WHERE state='verified'").fetchone()
        return row[0]

    def evidence_record(self, revision: int) -> dict | None:
        """Read private ledger metadata without returning signatures or signed payloads."""
        _revision(revision)
        row = self._db.execute("SELECT * FROM broadcast_release WHERE revision=?", (revision,)).fetchone()
        if row is None:
            return None
        manifest = self._stored_manifest(row)
        if manifest is None:
            return None
        return {"schema_version": "1", "channel": self.channel, "host_group": self.host_group,
                "restore_revision": manifest.restore_revision, "rollback_from_revision": manifest.rollback_from_revision,
                "expected_image_digest": manifest.image_digest, "expected_playlist_digest": manifest.playlist_digest,
                "grant_revision": manifest.grant_revision,
                **{key: row[key] for key in row.keys() if key not in {"signature", "manifest"}}}

    def _approvals(self, candidate: ReleaseManifestV2, rules: ReleaseRules,
                   machines: MachinePolicy, now: datetime) -> GateDecision | None:
        if (candidate.channel, candidate.host_group) != (self.channel, self.host_group):
            return GateDecision(False, "wrong_scope", SecurityEvent.INVALID_RELEASE)
        if (rules.channel, rules.host_group) != (self.channel, self.host_group) or rules.expires_at <= now:
            return GateDecision(False, "current_approval_unavailable", SecurityEvent.VERIFICATION_UNAVAILABLE)
        if candidate.epoch != rules.epoch:
            return GateDecision(False, "wrong_epoch", SecurityEvent.REPLAY_BLOCKED)
        if (candidate.image_digest, candidate.playlist_digest) not in rules.approved_artifacts:
            return GateDecision(False, "artifacts_unapproved", SecurityEvent.INVALID_RELEASE)
        if candidate.grant_revision != rules.grant_revision:
            return GateDecision(False, "rights_grant_not_current", SecurityEvent.INVALID_RELEASE)
        signer = machines.inventory.get(candidate.signer_id)
        if (candidate.signer_id != rules.signer_id or signer is None or not signer.active_at(now)
                or signer.kind is not CredentialKind.RELEASE_SIGNING or signer.zone is not Zone.RELEASE_APPROVAL
                or signer.issued_at > candidate.issued_at):
            event = (SecurityEvent.CREDENTIAL_REVOKED if signer and signer.state is CredentialState.REVOKED
                     else SecurityEvent.INVALID_RELEASE)
            return GateDecision(False, "signer_unavailable", event)
        return None

    def _check(self, candidate: ReleaseManifestV2, signature: bytes, rules: ReleaseRules,
               machines: MachinePolicy, now: datetime) -> GateDecision | None:
        decision = self._approvals(candidate, rules, machines, now)
        if decision is not None:
            return decision
        if not candidate.issued_at <= now < candidate.expires_at:
            return GateDecision(False, "outside_release_window", SecurityEvent.INVALID_RELEASE)
        if self._verifier is None:
            return GateDecision(False, "signature_verifier_missing", SecurityEvent.VERIFICATION_UNAVAILABLE)
        if not isinstance(signature, bytes) or len(signature) > 512 or not signature_valid(candidate, signature, self._verifier):
            return GateDecision(False, "invalid_signature", SecurityEvent.INVALID_RELEASE)
        return None

    def _check_checkpoint(self, latest: sqlite3.Row | None, rules: ReleaseRules) -> GateDecision | None:
        checkpoint = rules.checkpoint
        if checkpoint is None:
            return None
        if latest is None or latest["revision"] < checkpoint.revision:
            return GateDecision(False, "ledger_behind_checkpoint", SecurityEvent.REPLAY_BLOCKED)
        row = self._db.execute("SELECT * FROM broadcast_release WHERE revision=?", (checkpoint.revision,)).fetchone()
        if row is None or row["manifest_digest"] != checkpoint.manifest_digest:
            return GateDecision(False, "ledger_checkpoint_mismatch", SecurityEvent.REPLAY_BLOCKED)
        if self._stored_manifest(row) is None:
            return self._ledger_unavailable()
        if (row["state"] not in _CHECKPOINT_SUCCESSORS[checkpoint.state]
                or (checkpoint.state == "activation_authorized" and row["activation_at"] is None)):
            return GateDecision(False, "ledger_behind_checkpoint", SecurityEvent.REPLAY_BLOCKED)
        return None

    def _rollback_target(self, candidate: ReleaseManifestV2, latest: sqlite3.Row | None,
                         needs_recovery: bool, rules: ReleaseRules) -> GateDecision | None:
        if (latest is None or not needs_recovery or latest["revision"] != candidate.rollback_from_revision):
            return GateDecision(False, "rollback_requires_failed_or_invalidated_release", SecurityEvent.INVALID_RELEASE)
        for row in self._db.execute("""
            SELECT * FROM broadcast_release WHERE state='verified' AND revision<? ORDER BY revision DESC
        """, (latest["revision"],)):
            previous = self._stored_manifest(row)
            if previous is None:
                return self._ledger_unavailable()
            artifact = (previous.image_digest, previous.playlist_digest)
            if artifact in rules.approved_artifacts:
                if (previous.revision == candidate.restore_revision
                        and artifact == (candidate.image_digest, candidate.playlist_digest)):
                    return None
                break
        return GateDecision(False, "rollback_target_not_currently_eligible", SecurityEvent.INVALID_RELEASE)

    def stage(self, candidate: ReleaseManifestV2, signature: bytes, *, peer: AuthenticatedPeer,
              machines: MachinePolicy, rules: ReleaseRules, now: datetime) -> GateDecision:
        require_instant(now)
        if type(candidate) is not ReleaseManifestV2:
            return GateDecision(False, "versioned_manifest_required", SecurityEvent.INVALID_RELEASE)
        rollback = candidate.restore_revision is not None
        action = Action.STAGE_ROLLBACK if rollback else Action.STAGE_RELEASE
        if not machines.permits(peer, action, self.channel, now):
            return GateDecision(False, "stage_not_authorized", SecurityEvent.UNAUTHORIZED_OPERATION)
        decision = self._check(candidate, signature, rules, machines, now)
        if decision is not None:
            return decision
        with self._transaction():
            latest = self._latest()
            checkpoint = self._check_checkpoint(latest, rules)
            if checkpoint is not None:
                return checkpoint
            unfinished = needs_recovery = False
            if latest is not None:
                if candidate.revision <= latest["revision"] or candidate.epoch < latest["epoch"]:
                    return GateDecision(False, "release_replay", SecurityEvent.REPLAY_BLOCKED)
                previous = self._stored_manifest(latest)
                if previous is None:
                    return self._ledger_unavailable()
                unfinished = latest["state"] in ("staged", "activation_authorized")
                invalidated = self._approvals(previous, rules, machines, now) is not None
                needs_recovery = (latest["state"] == "failed" or invalidated
                                  or (unfinished and previous.expires_at <= now))
                if unfinished and not needs_recovery:
                    return GateDecision(False, "release_in_progress", SecurityEvent.VERIFICATION_UNAVAILABLE)
            if rollback:
                decision = self._rollback_target(candidate, latest, needs_recovery, rules)
                if decision is not None:
                    return decision
            if unfinished:
                self._db.execute("UPDATE broadcast_release SET state='failed', failure=? WHERE revision=?",
                                 ("approval_invalidated_or_expired", latest["revision"]))
            payload = candidate.bytes_to_sign()
            self._db.execute("""
                INSERT INTO broadcast_release(revision, epoch, manifest, manifest_digest, signature,
                                              state, staged_by, staged_at)
                VALUES (?, ?, ?, ?, ?, 'staged', ?, ?)
            """, (candidate.revision, candidate.epoch, payload, sha256(payload).hexdigest(), signature,
                  peer.principal, now.isoformat()))
        return GateDecision(True, "staged")

    def authorize_activation(self, revision: int, manifest_digest: str, *, peer: AuthenticatedPeer,
                             machines: MachinePolicy, rules: ReleaseRules, now: datetime) -> GateDecision:
        _revision(revision)
        require_digest(manifest_digest)
        require_instant(now)
        if not machines.permits(peer, Action.AUTHORIZE_ACTIVATION, self.channel, now):
            return GateDecision(False, "activation_not_authorized", SecurityEvent.UNAUTHORIZED_OPERATION)
        with self._transaction():
            latest = self._latest()
            checkpoint = self._check_checkpoint(latest, rules)
            if checkpoint is not None:
                return checkpoint
            if (latest is None or latest["revision"] != revision or latest["state"] != "staged"
                    or latest["manifest_digest"] != manifest_digest or now < datetime.fromisoformat(latest["staged_at"])):
                return GateDecision(False, "no_matching_staged_release", SecurityEvent.REPLAY_BLOCKED)
            candidate = self._stored_manifest(latest)
            if candidate is None:
                return self._ledger_unavailable()
            if candidate.restore_revision is not None and peer.principal == latest["staged_by"]:
                return GateDecision(False, "independent_host_required", SecurityEvent.UNAUTHORIZED_OPERATION)
            decision = self._check(candidate, latest["signature"], rules, machines, now)
            if decision is not None:
                return decision
            self._db.execute("""UPDATE broadcast_release SET state='activation_authorized',
                activation_by=?, activation_at=? WHERE revision=?""",
                (peer.principal, now.isoformat(), revision))
        return GateDecision(True, "activation_authorized")

    def verify_deployment(self, installation: InstallationEvidence, playback: PlaybackEvidence, *,
                          installer: AuthenticatedPeer, observer: AuthenticatedPeer, machines: MachinePolicy,
                          rules: ReleaseRules, now: datetime) -> GateDecision:
        require_instant(now)
        if type(installation) is not InstallationEvidence or type(playback) is not PlaybackEvidence:
            return GateDecision(False, "independent_evidence_missing", SecurityEvent.VERIFICATION_UNAVAILABLE)
        if (not machines.permits(installer, Action.ATTEST_INSTALLATION, self.channel, now)
                or not machines.permits(observer, Action.ATTEST_PLAYBACK, self.channel, now)
                or installer.principal == observer.principal):
            return GateDecision(False, "independent_observers_required", SecurityEvent.UNAUTHORIZED_OPERATION)
        with self._transaction():
            latest = self._latest()
            checkpoint = self._check_checkpoint(latest, rules)
            if checkpoint is not None:
                return checkpoint
            if (latest is None or latest["state"] != "activation_authorized"
                    or installation.revision != latest["revision"] or playback.revision != latest["revision"]
                    or installation.manifest_digest != latest["manifest_digest"]
                    or playback.manifest_digest != latest["manifest_digest"]):
                return GateDecision(False, "evidence_binding_mismatch", SecurityEvent.DEPLOYMENT_MISMATCH)
            if {installer.principal, observer.principal} & {latest["staged_by"], latest["activation_by"]}:
                return GateDecision(False, "independent_observers_required", SecurityEvent.UNAUTHORIZED_OPERATION)
            authorized_at = datetime.fromisoformat(latest["activation_at"])
            if (not authorized_at <= installation.observed_at <= playback.started_at < playback.observed_at <= now
                    or now - installation.observed_at > _MAX_OBSERVATION_AGE
                    or not installer.issued_at <= installation.observed_at < installer.expires_at
                    or not observer.issued_at <= playback.started_at < observer.expires_at
                    or installation.evidence_id == playback.evidence_id):
                return GateDecision(False, "evidence_not_current", SecurityEvent.VERIFICATION_UNAVAILABLE)
            if self._db.execute("""
                SELECT 1 FROM broadcast_release WHERE installation_id IN (?, ?) OR playback_id IN (?, ?)
            """, (installation.evidence_id, playback.evidence_id) * 2).fetchone():
                return GateDecision(False, "evidence_replay", SecurityEvent.REPLAY_BLOCKED)
            candidate = self._stored_manifest(latest)
            if candidate is None:
                return self._ledger_unavailable()
            decision = self._check(candidate, latest["signature"], rules, machines, now)
            if decision is not None:
                return decision
            if (installation.image_digest, installation.playlist_digest) != (candidate.image_digest, candidate.playlist_digest):
                failure, event = "installed_artifact_mismatch", SecurityEvent.DEPLOYMENT_MISMATCH
            elif playback.frames_after <= playback.frames_before:
                failure, event = "playback_not_progressing", SecurityEvent.PLAYBACK_UNAVAILABLE
            else:
                failure, event = None, None
            self._db.execute("""
                UPDATE broadcast_release SET state=?, failure=?, installation_id=?, installation_by=?, installed_at=?,
                    observed_image_digest=?, observed_playlist_digest=?,
                    playback_id=?, playback_by=?, playback_started_at=?, playback_observed_at=?,
                    frames_before=?, frames_after=? WHERE revision=?
            """, ("verified" if failure is None else "failed", failure, installation.evidence_id,
                  installer.principal, installation.observed_at.isoformat(), installation.image_digest,
                  installation.playlist_digest, playback.evidence_id,
                  observer.principal, playback.started_at.isoformat(), playback.observed_at.isoformat(),
                  playback.frames_before, playback.frames_after, candidate.revision))
        return GateDecision(failure is None, failure or "deployment_verified", event)


    def current_verification(
        self, revision: int, manifest_digest: str, *, machines: MachinePolicy,
        rules: ReleaseRules, now: datetime, observations_current,
    ) -> GateDecision:
        """Read a current, independently verified release without authorizing activation."""
        _revision(revision)
        require_digest(manifest_digest)
        require_instant(now)
        latest = self._latest()
        checkpoint = self._check_checkpoint(latest, rules)
        if checkpoint is not None:
            return checkpoint
        if (latest is None or latest["revision"] != revision or latest["manifest_digest"] != manifest_digest
                or latest["state"] != "verified"):
            return GateDecision(False, "release_not_currently_verified", SecurityEvent.VERIFICATION_UNAVAILABLE)
        candidate = self._stored_manifest(latest)
        if candidate is None:
            return self._ledger_unavailable()
        decision = self._check(candidate, latest["signature"], rules, machines, now)
        if decision is not None:
            return decision
        if (latest["observed_image_digest"], latest["observed_playlist_digest"]) != (
            candidate.image_digest, candidate.playlist_digest
        ) or not latest["installation_id"] or not latest["playback_id"]:
            return self._ledger_unavailable()
        try:
            approved = observations_current(
                revision, manifest_digest, latest["installation_id"], latest["playback_id"], now
            ) is True
        except Exception:
            approved = False
        if not approved:
            return GateDecision(False, "independent_evidence_not_current", SecurityEvent.VERIFICATION_UNAVAILABLE)
        try:
            observed = datetime.fromisoformat(latest["playback_observed_at"])
            if (not timedelta(0) <= now - observed <= _MAX_OBSERVATION_AGE
                    or latest["frames_after"] <= latest["frames_before"]):
                return GateDecision(False, "playback_evidence_stale", SecurityEvent.PLAYBACK_UNAVAILABLE)
        except (ValueError, TypeError):
            return self._ledger_unavailable()
        return GateDecision(True, "release_currently_verified")
