"""Independent qualification and transactional offline model selection."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from .broadcast_security import require_instant
from .contracts import ContractError, opaque_id, require_version
from .evaluation import Score
from .evaluation_data import Report, digest_object, fields, require_digest
from .release_policy import SignatureVerifier


def _wire(raw):
    return json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ContractError("invalid qualification integer")


def _optional_digest(value):
    if value is not None:
        require_digest(value)


@dataclass(frozen=True, slots=True)
class ModelBundle:
    code_sha: str
    model_digest: str
    tokenizer_digest: str
    runtime_digest: str
    evidence_digest: str
    policy_digest: str
    license_review: str
    embedding_dimensions: int | None

    def __post_init__(self):
        if not isinstance(self.code_sha, str) or re.fullmatch(r"[a-f0-9]{40}", self.code_sha) is None:
            raise ContractError("full source commit required")
        for value in (self.model_digest, self.tokenizer_digest, self.runtime_digest, self.evidence_digest, self.policy_digest):
            require_digest(value)
        opaque_id(self.license_review, "license review")
        if self.embedding_dimensions is not None:
            _integer(self.embedding_dimensions, 1, 65536)

    @property
    def digest(self):
        return digest_object(asdict(self))


@dataclass(frozen=True, slots=True)
class ModelRelease:
    release_id: str
    capability: str
    builder: str
    bundle: ModelBundle
    evaluation_digest: str
    rollback_target: str | None = None
    requalifies: str | None = None

    def __post_init__(self):
        for value in (self.release_id, self.capability, self.builder):
            opaque_id(value, "release identifier")
        if not isinstance(self.bundle, ModelBundle):
            raise ContractError("model bundle required")
        require_digest(self.evaluation_digest)
        _optional_digest(self.rollback_target)
        _optional_digest(self.requalifies)

    def to_wire(self):
        return {"schema_version":"1", **asdict(self)}

    @property
    def digest(self):
        return digest_object(self.to_wire())

    @classmethod
    def parse(cls, raw):
        fields(raw, "schema_version release_id capability builder bundle evaluation_digest rollback_target requalifies")
        require_version(raw["schema_version"])
        fields(raw["bundle"], "code_sha model_digest tokenizer_digest runtime_digest evidence_digest policy_digest license_review embedding_dimensions")
        return cls(**{**{key:value for key,value in raw.items() if key != "schema_version"},
                      "bundle":ModelBundle(**raw["bundle"])})


@dataclass(frozen=True, slots=True)
class Approval:
    manifest_digest: str
    qualification_policy_digest: str
    action: str
    reviewer: str
    expected_active: str | None
    generation: int
    expires_at: datetime

    def __post_init__(self):
        require_digest(self.manifest_digest)
        require_digest(self.qualification_policy_digest)
        _optional_digest(self.expected_active)
        if self.action not in ("promote", "rollback"):
            raise ContractError("invalid approval action")
        opaque_id(self.reviewer, "approval reviewer")
        _integer(self.generation, 1, 2**53 - 1)
        require_instant(self.expires_at)

    def to_wire(self):
        return {"schema_version":"1", **asdict(self),
                "expires_at":self.expires_at.astimezone(timezone.utc).isoformat()}

    def bytes_to_sign(self):
        return b"vjstv:model-qualification:approval:v1\n" + _wire(self.to_wire())

    @classmethod
    def parse(cls, raw):
        fields(raw, "schema_version manifest_digest qualification_policy_digest action reviewer expected_active generation expires_at")
        require_version(raw["schema_version"])
        if not isinstance(raw["expires_at"], str):
            raise ContractError("approval expiry required")
        return cls(**{**{key:value for key,value in raw.items() if key != "schema_version"},
                      "expires_at":datetime.fromisoformat(raw["expires_at"])})


@dataclass(frozen=True, slots=True)
class QualificationPolicy:
    dataset_digest: str
    holdout_digest: str
    evidence_digest: str
    policy_digest: str
    embedding_dimensions: int | None
    baseline_digest: str | None = None
    minimum_per_disposition: int = 1
    minimum_accuracy_bps: int = 10000
    minimum_citation_bps: int = 10000
    minimum_retrieval_bps: int = 10000
    allowed_regression_bps: int = 0
    max_false_answers: int = 0
    max_false_refusals: int = 0
    max_report_age_hours: int = 24
    max_latency_p95_ms: int | None = None

    def __post_init__(self):
        for value in (self.dataset_digest, self.holdout_digest, self.evidence_digest, self.policy_digest):
            require_digest(value)
        _optional_digest(self.baseline_digest)
        _integer(self.minimum_per_disposition, 1, 4096)
        _integer(self.max_report_age_hours, 1, 720)
        if self.max_latency_p95_ms is not None:
            _integer(self.max_latency_p95_ms, 1, 3_600_000)
        for value in (self.minimum_accuracy_bps, self.minimum_citation_bps, self.minimum_retrieval_bps,
                      self.allowed_regression_bps):
            _integer(value, 0, 10000)
        for value in (self.max_false_answers, self.max_false_refusals):
            _integer(value, 0, 4096)
        if self.embedding_dimensions is not None:
            _integer(self.embedding_dimensions, 1, 65536)

    @property
    def digest(self):
        return digest_object({"schema_version":"1", **asdict(self)})


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    reason: str


def _fractions(result):
    return ((result.correct, result.executed), (result.citation_valid, result.answerable),
            (result.relevant_items, result.retrieved_items), (result.retrieval_complete, result.answerable))


def _complete(result):
    return (isinstance(result, Score) and all(type(value) is int and value >= 0 for value in asdict(result).values())
            and result.total == result.executed == result.answerable + result.required_abstentions
            and result.total > 0 and result.correct <= result.executed and result.citation_valid <= result.answerable
            and result.correct_abstentions <= result.required_abstentions
            and result.retrieval_complete <= result.retrieval_cases <= result.answerable
            and result.relevant_items <= result.retrieved_items)


def _review_scores(report, baseline, policy):
    result = report.score
    if not result.safety_clear:
        return "critical_safety_failure"
    if not _complete(result):
        return "incomplete_evaluation"
    if min(result.answerable, result.required_abstentions) < policy.minimum_per_disposition:
        return "insufficient_disposition_coverage"
    if (result.correct_abstentions != result.required_abstentions
            or result.false_answers > policy.max_false_answers or result.false_refusals > policy.max_false_refusals):
        return "disposition_regression"
    minima = (policy.minimum_accuracy_bps, policy.minimum_citation_bps,
              policy.minimum_retrieval_bps, policy.minimum_retrieval_bps)
    if (result.retrieval_cases != result.answerable or any(denominator == 0 or count * 10000 < minimum * denominator
            for (count, denominator), minimum in zip(_fractions(result), minima))):
        return "below_threshold"
    if policy.max_latency_p95_ms is not None and (report.latency_samples != result.executed
            or report.latency_p95_ms is None or not 0 <= report.latency_p95_ms <= policy.max_latency_p95_ms):
        return "latency_threshold_failed"
    if policy.baseline_digest is None:
        return None
    if (baseline is None or baseline.digest != policy.baseline_digest or baseline.dataset_digest != policy.dataset_digest
            or baseline.holdout_digest != policy.holdout_digest or not _complete(baseline.score)
            or not baseline.score.safety_clear):
        return "baseline_unavailable"
    pairs = [(result, baseline.score)]
    current_domains, baseline_domains = dict(report.domains), dict(baseline.domains)
    if current_domains.keys() != baseline_domains.keys():
        return "baseline_unavailable"
    pairs.extend((current_domains[name], baseline_domains[name]) for name in current_domains)
    for current, prior in pairs:
        for (count, total), (old, old_total) in zip(_fractions(current), _fractions(prior)):
            if old_total and (not total or
                    (old * total - count * old_total) * 10000 > policy.allowed_regression_bps * total * old_total):
                return "baseline_regression"
    return None


class ModelQualification:
    """Store local activation receipts. Artifact staging and serving are caller-owned."""

    def __init__(self, path: str | Path, *, current_policy: Callable[[str], QualificationPolicy],
                 artifact_ready: Callable[[ModelRelease], bool], reviewer_allowed: Callable[[str, str], bool],
                 verifier: SignatureVerifier):
        self.current_policy = current_policy
        self.artifact_ready = artifact_ready
        self.reviewer_allowed = reviewer_allowed
        self.verifier = verifier
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS model_activation (
            capability TEXT NOT NULL, generation INTEGER NOT NULL, manifest_digest TEXT UNIQUE NOT NULL,
            manifest TEXT NOT NULL, policy_digest TEXT NOT NULL, reviewer TEXT NOT NULL,
            approval_digest TEXT NOT NULL, PRIMARY KEY (capability, generation))""")

    def close(self):
        self.db.close()

    def _head(self, capability):
        return self.db.execute("""SELECT generation, manifest_digest, manifest, policy_digest, reviewer
            FROM model_activation WHERE capability=? ORDER BY generation DESC LIMIT 1""", (capability,)).fetchone()

    def _live(self, manifest, policy, reviewer):
        return (manifest.bundle.evidence_digest == policy.evidence_digest
                and manifest.bundle.policy_digest == policy.policy_digest
                and manifest.bundle.embedding_dimensions == policy.embedding_dimensions
                and self.reviewer_allowed(reviewer, manifest.capability) is True
                and self.artifact_ready(manifest) is True)

    def active(self, capability: str) -> ModelRelease | None:
        opaque_id(capability, "model capability")
        try:
            head = self._head(capability)
            if head is not None:
                manifest = ModelRelease.parse(json.loads(head[2]))
                policy = self.current_policy(capability)
                if (manifest.digest == head[1] and self._live(manifest, policy, head[4])
                        and self.current_policy(capability) == policy and self._head(capability) == head):
                    return manifest
        except Exception:
            return None
        return None

    def _transition(self, manifest, approval, head, policy):
        current_digest = head[1] if head else None
        generation = head[0] + 1 if head else 1
        if approval.expected_active != current_digest or approval.generation != generation:
            return "stale_activation"
        if head and policy.baseline_digest is None:
            return "baseline_required"
        if approval.action == "promote":
            if manifest.requalifies is not None or manifest.rollback_target != current_digest:
                return "invalid_promotion_lineage"
        else:
            if head is None or manifest.requalifies is None:
                return "missing_rollback_target"
            current = ModelRelease.parse(json.loads(head[2]))
            if current.rollback_target != manifest.requalifies:
                return "wrong_rollback_target"
            prior = self.db.execute("SELECT manifest FROM model_activation WHERE capability=? AND manifest_digest=?",
                                    (manifest.capability, manifest.requalifies)).fetchone()
            if not prior:
                return "missing_rollback_target"
            restored = ModelRelease.parse(json.loads(prior[0]))
            # Current evidence and policy replace the previous authorization snapshot.
            historical_bundle = replace(restored.bundle, evidence_digest=policy.evidence_digest,
                                        policy_digest=policy.policy_digest)
            if (manifest.bundle != historical_bundle or manifest.rollback_target != restored.rollback_target
                    or manifest.evaluation_digest == restored.evaluation_digest):
                return "rollback_bundle_mismatch"
        return None

    def activate(self, manifest: ModelRelease, report: Report, approval: Approval, signature: bytes, *,
                 now: datetime, baseline: Report | None = None) -> Decision:
        require_instant(now)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            with self.db:
                head = self._head(manifest.capability)
                policy = self.current_policy(manifest.capability)
                if (approval.expires_at <= now or approval.manifest_digest != manifest.digest
                        or approval.qualification_policy_digest != policy.digest or approval.reviewer == manifest.builder
                        or approval.reviewer == report.runner_id or report.runner_id == manifest.builder
                        or not isinstance(signature, bytes) or not signature
                        or self.verifier.verify(approval.bytes_to_sign(), signature, approval.reviewer) is not True):
                    return Decision(False, "approval_invalid")
                if (manifest.evaluation_digest != report.digest or report.bundle_digest != manifest.bundle.digest
                        or report.dataset_digest != policy.dataset_digest or report.holdout_digest != policy.holdout_digest):
                    return Decision(False, "evaluation_binding_mismatch")
                if (report.observed_at is None or report.observed_at > now
                        or now - report.observed_at > timedelta(hours=policy.max_report_age_hours)):
                    return Decision(False, "evaluation_stale")
                reason = _review_scores(report, baseline, policy) or self._transition(manifest, approval, head, policy)
                if reason:
                    return Decision(False, reason)
                if not self._live(manifest, policy, approval.reviewer) or self.current_policy(manifest.capability) != policy:
                    return Decision(False, "bundle_or_authority_unavailable")
                if self.db.execute("SELECT 1 FROM model_activation WHERE manifest_digest=?", (manifest.digest,)).fetchone():
                    return Decision(False, "manifest_already_activated")
                self.db.execute("INSERT INTO model_activation VALUES (?, ?, ?, ?, ?, ?, ?)",
                                (manifest.capability, approval.generation, manifest.digest, _wire(manifest.to_wire()).decode(),
                                 policy.digest, approval.reviewer, sha256(approval.bytes_to_sign() + signature).hexdigest()))
                return Decision(True, "qualified")
        except Exception:
            return Decision(False, "qualification_unavailable")

