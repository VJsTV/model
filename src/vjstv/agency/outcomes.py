"""Private, purpose-limited exposure and reviewed outcome records for offline evaluation."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
import json
import sqlite3

from ..contracts import ContractError, EvidenceRef, _wire_object, require_version
from ..research_ingestion import _open_private_index
from .agent_contracts import Scope, count, digest, identifier, instant, permit, stable, timestamp


class Access(StrEnum):
    RECORD_EXPOSURE = "record_exposure"
    REVIEW_OUTCOME = "review_outcome"
    EVALUATE = "offline_matching_evaluation"
    WITHDRAW = "withdraw_outcome"


class ArtistResponse(StrEnum):
    UNKNOWN = "unknown"
    UNANSWERED = "unanswered"
    INTERESTED = "interested"
    DECLINED = "declined"


class ClientDecision(StrEnum):
    UNKNOWN = "unknown"
    SELECTED = "selected"
    DECLINED = "declined"


class Completion(StrEnum):
    UNKNOWN = "unknown"
    CANCELLED = "cancelled"
    COMPLETE = "complete"


class Satisfaction(StrEnum):
    UNKNOWN = "unknown"
    POSITIVE = "positive"
    NEGATIVE = "negative"


class Reason(StrEnum):
    UNKNOWN = "unknown"
    CREATIVE_FIT = "creative_fit"
    BUDGET = "budget"
    GEOGRAPHY = "geography"
    AVAILABILITY = "availability"
    CLIENT_CANCELLED = "client_cancelled"
    ARTIST_CANCELLED = "artist_cancelled"
    RIGHTS = "rights"
    PRODUCTION = "production"


def _proof(value):
    if not isinstance(value, EvidenceRef) or value.reviewed is not True:
        raise ContractError("feedback requires reviewed evidence")


def _versioned(raw, cls, optional=frozenset()):
    _wire_object(raw, {"schema_version", *cls.__dataclass_fields__} - optional, optional)
    require_version(raw["schema_version"])


@dataclass(frozen=True, slots=True)
class Exposure:
    id: str
    scope: Scope
    slate: str
    artist: str
    organization: str
    edition: str
    campaign: str
    model_version: str
    eligible: bool
    eligible_at: datetime
    shown_at: datetime | None
    shown_rank: int | None
    shortlisted: bool
    cold_start: bool
    paid_placement: bool
    feature_available_at: datetime
    retrieval_score: int
    verified_fit: int
    retain_until: datetime
    evidence: EvidenceRef
    project: str | None = None

    def __post_init__(self):
        identifier(self.id, self.slate, self.artist, self.organization, self.edition, self.campaign, self.model_version)
        if self.project is not None:
            identifier(self.project)
        if not isinstance(self.scope, Scope) or any(
            type(value) is not bool for value in (self.eligible, self.shortlisted, self.cold_start, self.paid_placement)
        ):
            raise ContractError("invalid exposure scope")
        if (self.shown_at is None) != (self.shown_rank is None) or self.shortlisted and self.shown_at is None:
            raise ContractError("shortlists and ranks require an actual shown position")
        if self.shown_at is not None:
            count(self.shown_rank, 100)
            if instant(self.shown_at) < instant(self.eligible_at):
                raise ContractError("exposure predates eligibility review")
        if instant(self.retain_until) <= instant(self.shown_at or self.eligible_at):
            raise ContractError("exposure needs an explicit retention window")
        instant(self.feature_available_at)
        count(self.retrieval_score, 100, 0)
        count(self.verified_fit, 100, 0)
        _proof(self.evidence)

    def to_wire(self):
        return {"schema_version": "1", **asdict(self), "eligible_at": instant(self.eligible_at).isoformat(),
                "shown_at": instant(self.shown_at).isoformat() if self.shown_at is not None else None,
                "feature_available_at": instant(self.feature_available_at).isoformat(),
                "retain_until": instant(self.retain_until).isoformat()}

    @classmethod
    def parse(cls, raw):
        _versioned(raw, cls, {"project"})
        fields = {name: raw.get(name) for name in cls.__dataclass_fields__}
        fields["scope"] = Scope.parse(raw["scope"])
        for name in ("eligible_at", "feature_available_at", "retain_until"):
            fields[name] = timestamp(raw[name])
        fields["shown_at"] = timestamp(raw["shown_at"]) if raw["shown_at"] is not None else None
        fields["evidence"] = EvidenceRef.parse(raw["evidence"])
        return cls(**fields)


@dataclass(frozen=True, slots=True)
class PreferenceReview:
    dimension: str
    value: str
    position: str
    evidence: EvidenceRef

    def __post_init__(self):
        if self.dimension not in ("format", "territory", "schedule") or self.position not in ("prefer", "avoid"):
            raise ContractError("invalid artist preference classification")
        identifier(self.value)
        _proof(self.evidence)

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(**{**raw, "evidence": EvidenceRef.parse(raw["evidence"])})


@dataclass(frozen=True, slots=True)
class Feedback:
    id: str
    exposure_id: str
    revision: int
    recorded_by: str
    reviewer: str
    decided_at: datetime
    reviewed_at: datetime
    artist_response: ArtistResponse
    client_decision: ClientDecision
    completion: Completion
    satisfaction: Satisfaction
    reason: Reason
    disputed: bool
    evidence: EvidenceRef
    completion_evidence: EvidenceRef | None = None
    preference: PreferenceReview | None = None

    def __post_init__(self):
        identifier(self.id, self.exposure_id, self.recorded_by, self.reviewer)
        count(self.revision, 999999)
        _proof(self.evidence)
        if self.completion_evidence is not None:
            _proof(self.completion_evidence)
            if self.completion is not Completion.COMPLETE or self.completion_evidence == self.evidence:
                raise ContractError("completion needs separate evidence")
        if self.preference is not None and not isinstance(self.preference, PreferenceReview):
            raise ContractError("invalid reviewed artist preference")
        if (self.recorded_by == self.reviewer or instant(self.decided_at) > instant(self.reviewed_at)
                or type(self.disputed) is not bool
                or any(not isinstance(value, kind) for value, kind in (
                    (self.artist_response, ArtistResponse), (self.client_decision, ClientDecision),
                    (self.completion, Completion), (self.satisfaction, Satisfaction), (self.reason, Reason),
                )) or self.satisfaction is not Satisfaction.UNKNOWN and self.completion is not Completion.COMPLETE):
            raise ContractError("invalid independently reviewed outcome")

    def to_wire(self):
        return {"schema_version": "1", **asdict(self), "decided_at": instant(self.decided_at).isoformat(),
                "reviewed_at": instant(self.reviewed_at).isoformat()}

    @classmethod
    def parse(cls, raw):
        _versioned(raw, cls, {"completion_evidence", "preference"})
        fields = {name: raw.get(name) for name in cls.__dataclass_fields__}
        for name in ("decided_at", "reviewed_at"):
            fields[name] = timestamp(raw[name])
        try:
            for name, kind in (("artist_response", ArtistResponse), ("client_decision", ClientDecision),
                               ("completion", Completion), ("satisfaction", Satisfaction), ("reason", Reason)):
                fields[name] = kind(raw[name])
        except (ValueError, TypeError):
            raise ContractError("unknown reviewed outcome classification") from None
        fields["evidence"] = EvidenceRef.parse(raw["evidence"])
        if fields["completion_evidence"] is not None:
            fields["completion_evidence"] = EvidenceRef.parse(fields["completion_evidence"])
        if fields["preference"] is not None:
            fields["preference"] = PreferenceReview.parse(fields["preference"])
        return cls(**fields)


@dataclass(frozen=True, slots=True)
class Example:
    exposure: Exposure
    feedback: Feedback | None
    label: bool | None

    @property
    def groups(self):
        row = self.exposure
        return {(name, getattr(row, name)) for name in ("artist", "organization", "edition", "campaign", "slate")} | {
            ("project", row.project or row.scope.resource),
        }


@dataclass(frozen=True, slots=True)
class Dataset:
    as_of: datetime
    examples: tuple[Example, ...]
    exclusions: tuple[tuple[str, int], ...]

    @property
    def fingerprint(self):
        return digest({"schema_version": "1", "as_of": instant(self.as_of).isoformat(), "examples": [{
            "exposure": row.exposure.to_wire(), "feedback": row.feedback.to_wire() if row.feedback else None,
            "label": row.label,
        } for row in self.examples], "exclusions": dict(self.exclusions)})


def _label(exposure, feedback):
    if (feedback is None or not exposure.eligible or exposure.shown_rank is None or feedback.disputed
            or feedback.artist_response not in {ArtistResponse.INTERESTED, ArtistResponse.DECLINED}
            or feedback.completion is Completion.CANCELLED):
        return None
    if (feedback.completion is Completion.COMPLETE and feedback.artist_response is ArtistResponse.INTERESTED
            and feedback.client_decision is ClientDecision.SELECTED and feedback.satisfaction is Satisfaction.POSITIVE):
        return True
    if feedback.reason is Reason.CREATIVE_FIT and (
        feedback.artist_response is ArtistResponse.DECLINED or feedback.client_decision is ClientDecision.DECLINED
        or feedback.satisfaction is Satisfaction.NEGATIVE
    ):
        return False
    return None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS matching_exposure (
    tenant TEXT NOT NULL, scope TEXT NOT NULL, id TEXT NOT NULL, slate TEXT NOT NULL,
    artist TEXT NOT NULL, shown_rank INTEGER, body TEXT NOT NULL,
    PRIMARY KEY (tenant,id), UNIQUE (tenant,scope,slate,artist), UNIQUE (tenant,scope,slate,shown_rank)
);
CREATE TABLE IF NOT EXISTS reviewed_matching_outcome (
    tenant TEXT NOT NULL, exposure TEXT NOT NULL, revision INTEGER NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (tenant,exposure,revision), UNIQUE (tenant,id)
);
CREATE TABLE IF NOT EXISTS matching_outcome_withdrawal (
    tenant TEXT NOT NULL, exposure TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY (tenant,exposure)
);
"""


class OutcomeStore:
    """Store private reviewed matching telemetry outside Git and rebuild under current consent."""

    def __init__(self, path=":memory:", *, authorize, evidence_current, verify_review, withdrawn, clock,
                 verify_completion=lambda *_: False):
        self.authorize, self.evidence_current, self.verify_review, self.withdrawn = (
            authorize, evidence_current, verify_review, withdrawn
        )
        self.clock = clock
        self.verify_completion = verify_completion
        self._db = _open_private_index(path)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)

    def close(self):
        self._db.close()

    def _allow(self, actor, scope, access):
        identifier(actor)
        if not isinstance(scope, Scope) or not permit(self.authorize, actor, scope, access):
            raise PermissionError("matching outcome scope unavailable")

    def _active(self, scope, exposure, now):
        if instant(exposure.retain_until) <= now:
            return False
        local = self._db.execute("SELECT 1 FROM matching_outcome_withdrawal WHERE tenant=? AND exposure=?",
                                 (scope.tenant, exposure.id)).fetchone()
        if local is not None:
            return False
        try:
            return self.withdrawn(scope, exposure) is False
        except Exception:
            return False

    def _get(self, scope, key):
        row = self._db.execute(
            "SELECT body FROM matching_exposure WHERE tenant=? AND id=? AND scope=?",
            (scope.tenant, key, stable(asdict(scope))),
        ).fetchone()
        return Exposure.parse(json.loads(row["body"])) if row is not None else None

    def record(self, actor, exposure: Exposure):
        scope = exposure.scope
        self._allow(actor, scope, Access.RECORD_EXPOSURE)
        now = instant(self.clock())
        if (instant(exposure.shown_at or exposure.eligible_at) > now or not self._active(scope, exposure, now)
                or not permit(self.evidence_current, scope, exposure.evidence)):
            raise PermissionError("exposure is unavailable for approved collection")
        body = stable(exposure.to_wire())
        try:
            with self._db:
                self._db.execute("INSERT INTO matching_exposure VALUES (?,?,?,?,?,?,?)",
                                 (scope.tenant, stable(asdict(scope)), exposure.id, exposure.slate,
                                  exposure.artist, exposure.shown_rank, body))
        except sqlite3.IntegrityError:
            if self._get(scope, exposure.id) != exposure:
                raise ContractError("conflicting identifier, candidate or position in the exposure slate") from None

    def review(self, actor, scope, feedback: Feedback):
        self._allow(actor, scope, Access.REVIEW_OUTCOME)
        exposure = self._get(scope, feedback.exposure_id)
        now = instant(self.clock())
        if (actor != feedback.reviewer or exposure is None or not self._active(scope, exposure, now)
                or instant(feedback.reviewed_at) > now
                or instant(feedback.decided_at) < instant(exposure.shown_at or exposure.eligible_at)
                or not permit(self.evidence_current, scope, exposure.evidence)
                or not self._review_current(scope, exposure, feedback)):
            raise PermissionError("outcome review is unavailable")
        body = stable(feedback.to_wire())
        self._db.execute("BEGIN IMMEDIATE")
        try:
            last = self._db.execute(
                "SELECT revision,body FROM reviewed_matching_outcome WHERE tenant=? AND exposure=? "
                "ORDER BY revision DESC LIMIT 1", (scope.tenant, feedback.exposure_id),
            ).fetchone()
            if last is not None and feedback.revision <= last["revision"]:
                old = self._db.execute("SELECT body FROM reviewed_matching_outcome WHERE tenant=? AND id=?",
                                       (scope.tenant, feedback.id)).fetchone()
                if old is None or old["body"] != body:
                    raise ContractError("review revision must advance")
            else:
                if last is not None and instant(feedback.reviewed_at) < timestamp(json.loads(last["body"])["reviewed_at"]):
                    raise ContractError("review clock cannot move backwards")
                self._db.execute("INSERT INTO reviewed_matching_outcome VALUES (?,?,?,?,?)",
                                 (scope.tenant, feedback.exposure_id, feedback.revision, feedback.id, body))
            self._db.commit()
        except sqlite3.IntegrityError:
            self._db.rollback()
            raise ContractError("outcome review identifier has conflicting data") from None
        except BaseException:
            self._db.rollback()
            raise

    def withdraw(self, actor, scope, exposure_id, evidence):
        self._allow(actor, scope, Access.WITHDRAW)
        _proof(evidence)
        if self._get(scope, exposure_id) is None or not permit(self.evidence_current, scope, evidence):
            raise PermissionError("outcome withdrawal unavailable")
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO matching_outcome_withdrawal VALUES (?,?,?)",
                             (scope.tenant, exposure_id, stable(asdict(evidence))))

    def _latest(self, scope, exposure):
        row = self._db.execute(
            "SELECT body FROM reviewed_matching_outcome WHERE tenant=? AND exposure=? ORDER BY revision DESC LIMIT 1",
            (scope.tenant, exposure.id),
        ).fetchone()
        return Feedback.parse(json.loads(row["body"])) if row is not None else None

    def _review_current(self, scope, exposure, review):
        if (not permit(self.evidence_current, scope, review.evidence)
                or not permit(self.verify_review, scope, exposure, review)):
            return False
        if review.preference is not None and not permit(self.evidence_current, scope, review.preference.evidence):
            return False
        if review.completion is Completion.COMPLETE:
            return (review.completion_evidence is not None
                    and permit(self.evidence_current, scope, review.completion_evidence)
                    and permit(self.verify_completion, scope, exposure, review))
        return True

    def rebuild(self, actor, scopes, *, as_of):
        now = instant(self.clock())
        as_of = instant(as_of)
        if (as_of > now or not isinstance(scopes, tuple) or not 1 <= len(scopes) <= 128
                or any(not isinstance(scope, Scope) for scope in scopes) or len(set(scopes)) != len(scopes)):
            raise ContractError("invalid reviewed outcome rebuild")
        for scope in scopes:
            self._allow(actor, scope, Access.EVALUATE)
        reasons, rows = Counter(), []
        for scope in scopes:
            current = self._db.execute("SELECT body FROM matching_exposure WHERE tenant=? AND scope=? ORDER BY id",
                                       (scope.tenant, stable(asdict(scope))))
            for record in current:
                exposure = Exposure.parse(json.loads(record["body"]))
                if not self._active(scope, exposure, now) or not permit(self.evidence_current, scope, exposure.evidence):
                    reasons["withdrawn_expired_or_unadmitted"] += 1
                    continue
                if exposure.paid_placement:
                    reasons["paid_placement_excluded"] += 1
                    continue
                decision_point = instant(exposure.shown_at or exposure.eligible_at)
                if decision_point > as_of or instant(exposure.feature_available_at) > decision_point:
                    reasons["post_decision_features"] += 1
                    continue
                review = self._latest(scope, exposure)
                if review is not None and (
                    instant(review.reviewed_at) > as_of or not self._review_current(scope, exposure, review)
                ):
                    reasons["unadmitted_review"] += 1
                    review = None
                if review is not None and review.disputed:
                    reasons["disputed_review"] += 1
                    review = None
                rows.append(Example(exposure, review, _label(exposure, review)))
        for scope in scopes:
            self._allow(actor, scope, Access.EVALUATE)
        rebuilt = sorted(rows, key=lambda row: (row.exposure.scope.tenant, row.exposure.slate, row.exposure.id))
        return Dataset(as_of, tuple(rebuilt), tuple(sorted(reasons.items())))
