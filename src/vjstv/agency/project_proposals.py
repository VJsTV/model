"""Private project economics and separately authorized client draft projections."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from hashlib import sha256
import re

from ..contracts import ContractError, EvidenceRef, VERSION, _wire_object, opaque_id, require_version
from .projects import (
    Operation, ProjectConflict, ProjectDenied, ProjectJournal, ProjectState, Scope, Stage, Step, View,
    _digest, _items, _json, _stamp,
)


class Deliverable(StrEnum):
    REHEARSAL = "rehearsal"
    INSTALLATION = "installation"
    PERFORMANCE = "performance"
    TEARDOWN = "teardown"
    MEDIA_DELIVERY = "media_delivery"
    TECHNICAL_HANDOVER = "technical_handover"


def digest(body) -> str:
    return sha256(_json(body).encode()).hexdigest()


def _money(amount):
    if amount is not None and (type(amount) is not int or not 0 <= amount <= 10**12):
        raise ContractError("money requires nonnegative integer minor units or unknown")


def _sum(values):
    values = tuple(values)
    return sum(values) if all(value is not None for value in values) else None


def _proof(ref):
    if not isinstance(ref, EvidenceRef) or not ref.reviewed:
        raise ContractError("commercial estimates require reviewed evidence")


def _cite(ref):
    return {"evidence_id": ref.evidence_id, "source_revision": ref.source_revision}


@dataclass(frozen=True, slots=True)
class ArtistShare:
    artist: str
    gross: int | None
    commission_bps: int | None

    def __post_init__(self):
        opaque_id(self.artist, "artist share")
        _money(self.gross)
        if self.commission_bps is not None and (
            type(self.commission_bps) is not int or not 0 <= self.commission_bps <= 10_000
        ):
            raise ContractError("commission must be integer basis points or unknown")

    @property
    def commission(self):
        if self.gross is None or self.commission_bps is None:
            return None
        return (self.gross * self.commission_bps + 5_000) // 10_000

    @property
    def net(self):
        return None if self.commission is None else self.gross - self.commission

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class Fee:
    currency: str
    client_charge: int | None
    crew: int | None
    travel: int | None
    usage: int | None
    contingency: int | None
    artists: tuple[ArtistShare, ...]

    def __post_init__(self):
        if not isinstance(self.currency, str) or re.fullmatch(r"[A-Z]{3}", self.currency) is None or self.currency in {
            "XXX", "XTS",
        }:
            raise ContractError("an explicit currency is required")
        for value in (self.client_charge, self.crew, self.travel, self.usage, self.contingency):
            _money(value)
        if (not isinstance(self.artists, tuple) or len(self.artists) > 16
                or any(not isinstance(share, ArtistShare) for share in self.artists)
                or len({share.artist for share in self.artists}) != len(self.artists)):
            raise ContractError("invalid artist compensation lines")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(**{name: val for name, val in raw.items() if name != "artists"},
                   artists=_items(raw["artists"], ArtistShare.parse))

    def to_wire(self):
        return {**asdict(self), "artists": [asdict(item) for item in self.artists]}


@dataclass(frozen=True, slots=True)
class DeliverableFee:
    milestone_id: str
    client_label: Deliverable
    fee: Fee

    def __post_init__(self):
        opaque_id(self.milestone_id, "milestone fee")
        if not isinstance(self.client_label, Deliverable) or not isinstance(self.fee, Fee):
            raise ContractError("invalid deliverable fee")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        try:
            label = Deliverable(raw["client_label"])
        except (ValueError, TypeError):
            raise ContractError("invalid client deliverable label") from None
        return cls(raw["milestone_id"], label, Fee.parse(raw["fee"]))

    def to_wire(self):
        return {"milestone_id": self.milestone_id, "client_label": self.client_label.value, "fee": self.fee.to_wire()}


@dataclass(frozen=True, slots=True)
class Proposal:
    scope: Scope
    revision: int
    brief_revision: str
    shortlist_digest: str
    availability_digest: str
    valued_on: date
    fees: tuple[DeliverableFee, ...]
    cancellation: tuple[Fee, ...] | None
    evidence: EvidenceRef
    client_evidence: EvidenceRef

    def __post_init__(self):
        if (not isinstance(self.scope, Scope) or type(self.revision) is not int or not 1 <= self.revision < 10**6
                or type(self.valued_on) is not date or not isinstance(self.fees, tuple)
                or len(self.fees) > 64 or any(not isinstance(item, DeliverableFee) for item in self.fees)):
            raise ContractError("invalid commercial proposal")
        opaque_id(self.brief_revision, "brief revision")
        for value in (self.shortlist_digest, self.availability_digest):
            _digest(value)
        _proof(self.evidence)
        _proof(self.client_evidence)
        if self.cancellation is not None and (not isinstance(self.cancellation, tuple) or len(self.cancellation) > 16
                or any(not isinstance(item, Fee) for item in self.cancellation)
                or len({item.currency for item in self.cancellation}) != len(self.cancellation)):
            raise ContractError("cancellation terms must be separate by currency")
        if len({(item.milestone_id, item.fee.currency) for item in self.fees}) != len(self.fees):
            raise ContractError("duplicate milestone fee in the same currency")
        labels = {}
        for item in self.fees:
            if labels.setdefault(item.milestone_id, item.client_label) != item.client_label:
                raise ContractError("client label conflicts across currencies")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__})
        require_version(raw["schema_version"])
        _wire_object(raw["scope"], {"tenant", "project"})
        try:
            valued_on = date.fromisoformat(raw["valued_on"])
        except (ValueError, TypeError):
            raise ContractError("invalid proposal valuation date") from None
        return cls(Scope(**raw["scope"]), raw["revision"], raw["brief_revision"], raw["shortlist_digest"],
                   raw["availability_digest"], valued_on, _items(raw["fees"], DeliverableFee.parse),
                   None if raw["cancellation"] is None else _items(raw["cancellation"], Fee.parse),
                   EvidenceRef.parse(raw["evidence"]), EvidenceRef.parse(raw["client_evidence"]))

    def to_wire(self):
        return {
            "schema_version": VERSION, "scope": asdict(self.scope), "revision": self.revision,
            "brief_revision": self.brief_revision, "shortlist_digest": self.shortlist_digest,
            "availability_digest": self.availability_digest, "valued_on": self.valued_on.isoformat(),
            "fees": [item.to_wire() for item in self.fees],
            "cancellation": None if self.cancellation is None else [item.to_wire() for item in self.cancellation],
            "evidence": asdict(self.evidence), "client_evidence": asdict(self.client_evidence),
        }

    @property
    def digest(self):
        return digest(self.to_wire())


def _summary(fees):
    """Integer totals for each currency. Unpriced inputs propagate to totals."""
    by_currency = defaultdict(list)
    for fee in fees:
        by_currency[fee.currency].append(fee)
    result = []
    for currency, rows in sorted(by_currency.items()):
        shares = [item for row in rows for item in row.artists]
        totals = {name: _sum(getattr(row, name) for row in rows)
                  for name in ("client_charge", "crew", "travel", "usage", "contingency")}
        totals.update(artist_gross=_sum(item.gross for item in shares),
                      agency_commission=_sum(item.commission for item in shares),
                      artist_net=_sum(item.net for item in shares))
        costs = _sum(totals[key] for key in ("crew", "travel", "usage", "contingency", "artist_net"))
        revenue = totals["client_charge"]
        result.append({"currency": currency, **{f"{key}_minor": value for key, value in totals.items()},
                       "contribution_minor": None if revenue is None or costs is None else revenue - costs})
    return result


def _key_issues(totals):
    result = []
    for row in totals:
        if any(value is None for value in row.values()):
            result.append(f"unknown_terms:{row['currency']}")
        if row["contribution_minor"] is not None and row["contribution_minor"] < 0:
            result.append(f"negative_contribution:{row['currency']}")
    return result


def _share_rows(fees):
    groups = defaultdict(list)
    for fee in fees:
        for share in fee.artists:
            groups[fee.currency, share.artist].append(share)
    return [{"currency": currency, "artist": artist, "gross_minor": _sum(row.gross for row in rows),
             "commission_minor": _sum(row.commission for row in rows), "net_minor": _sum(row.net for row in rows)}
            for (currency, artist), rows in sorted(groups.items())]


class ProjectProposals:
    """Commercial workflow over a journal and a trusted private proposal store."""

    def __init__(self, journal: ProjectJournal, *, lookup: Callable[[Scope, str], Proposal | None],
                 draft_ready: Callable[[Scope, str, ProjectState], bool]):
        self.journal = journal
        self.lookup = lookup
        self.draft_ready = draft_ready

    def _load(self, scope, revision, pin):
        proposal = self.lookup(scope, pin)
        if (not isinstance(proposal, Proposal) or proposal.scope != scope or proposal.revision != revision
                or proposal.digest != pin):
            raise ProjectDenied()
        return proposal

    def _bind(self, state, proposal):
        if (proposal.scope != state.scope or proposal.revision != state.revision
                or state.plan is None or state.shortlist is None or state.availability is None
                or proposal.brief_revision != state.plan.brief.source_revision
                or proposal.shortlist_digest != state.shortlist.operation.artifact
                or proposal.availability_digest != state.availability.operation.artifact
                or {item.milestone_id for item in proposal.fees} !=
                {item.id for item in state.plan.milestones if item.id not in state.accepted}):
            raise ProjectConflict("proposal must cover the current scope, team, dates and outstanding milestones")
        fees = [row.fee for row in proposal.fees]
        if any(share.artist not in state.plan.artists for fee in (*fees, *(proposal.cancellation or ()))
               for share in fee.artists):
            raise ProjectConflict("commercial terms name an artist outside the plan")

    def record_draft(self, scope: Scope, manager: str, op_id: str, revision: int, sequence: int, pin: str):
        """Record a private review draft. Incomplete pricing stays in internal review."""
        state = self.journal.read(scope, manager)
        proposal = self._load(scope, revision, pin)
        self._bind(state, proposal)
        if proposal.valued_on > self.journal.clock().astimezone(timezone.utc).date():
            raise ProjectConflict("future valuation cannot support this proposal")
        return self.journal.append(scope, manager, Operation(
            op_id, sequence, revision, Step.DRAFT, proposal.evidence, artifact=pin,
        ))

    def internal_estimate(self, scope, manager):
        state = self.journal.read(scope, manager)
        if state.draft is None:
            raise ProjectConflict("no current commercial draft")
        proposal = self._load(scope, state.revision, state.draft.operation.artifact)
        fees = [item.fee for item in proposal.fees]
        totals = _summary(fees)
        return {"schema_version": VERSION, "kind": "project_proposal_estimate", "estimate_only": True,
                "revision": state.revision, "proposal_digest": proposal.digest,
                "valued_on": proposal.valued_on.isoformat(), "totals": totals, "artists": _share_rows(fees),
                "review": _key_issues(totals), "citations": [_cite(proposal.evidence)]}

    def _ready(self, state, actor):
        try:
            return self.draft_ready(state.scope, actor, state) is True
        except Exception:
            return False

    def start_production(self, scope, manager, op_id, revision, sequence, pin, evidence):
        state = self.journal.read(scope, manager)
        if state.stage is Stage.PRODUCTION:
            # The journal's idempotent retry still checks the exact operation.
            if not any(event.operation.id == op_id for event in state.events):
                raise ProjectConflict("project is already in production")
        else:
            proposal = self._load(scope, revision, pin)
            self._bind(state, proposal)
            totals = _summary(item.fee for item in proposal.fees)
            if _key_issues(totals) or not self._ready(state, manager):
                raise ProjectDenied()
        return self.journal.append(scope, manager, Operation(
            op_id, sequence, revision, Step.START, evidence, artifact=pin,
        ))

    def client_draft(self, scope, client):
        state = self.journal._view(scope, client, View.CLIENT_DRAFT)
        if state.stage is not Stage.REVIEW or state.plan.client_reviewer != client:
            raise ProjectDenied()
        approval = state.reviews.get(state.plan.independent_reviewer)
        if (approval is None or approval.operation.step is not Step.INTERNAL_REVIEW
                or any(item.operation.step is Step.DECLINE for item in state.reviews.values())
                or state.availability.operation.valid_until <= self.journal.clock()
                or not self.journal.permitted(scope, approval.actor, state.revision, Step.INTERNAL_REVIEW)):
            raise ProjectDenied()
        proposal = self._load(scope, state.revision, state.draft.operation.artifact)
        self._bind(state, proposal)
        totals = _summary(item.fee for item in proposal.fees)
        if (_key_issues(totals) or not self._ready(state, client)
                or not self.journal.current(scope, state.plan_event.actor, state.plan.brief)
                or not all(self.journal.current(scope, event.actor, event.operation.evidence)
                           for event in (*state.prerequisites(), approval))
                or not self.journal.current(scope, client, proposal.client_evidence)
                or not self.journal.permitted(scope, client, state.revision, View.CLIENT_DRAFT)):
            raise ProjectDenied()
        labels = {item.milestone_id: item.client_label.value for item in proposal.fees}
        return {
            "schema_version": VERSION, "kind": "client_review_draft", "project_id": scope.project,
            "project_revision": state.revision, "valued_on": proposal.valued_on.isoformat(),
            "deliverables": [{"kind": labels[row.id], "starts_at": _stamp(row.starts_at), "due_at": _stamp(row.due_at)}
                             for row in state.plan.milestones if row.id in labels],
            "estimated_total": [{"currency": row["currency"], "minor_units": row["client_charge_minor"]}
                                for row in totals],
            "citations": [_cite(proposal.client_evidence)],
        }

    def settlement(self, scope, manager, as_of):
        if type(as_of) is not date or as_of > self.journal.clock().astimezone(timezone.utc).date():
            raise ContractError("settlement estimates require a current or past valuation date")
        state = self.journal.read(scope, manager)
        if state.stage not in {Stage.ACCEPTED, Stage.CANCELLED, Stage.RECONCILED, Stage.ARCHIVED}:
            raise ProjectConflict("settlement estimate requires final acceptance or cancellation")
        fees, issues, refs = [], [], {}

        def read(draft):
            proposal = self._load(scope, draft.operation.revision, draft.operation.artifact)
            if not self.journal.current(scope, manager, proposal.evidence):
                raise ProjectDenied()
            if proposal.valued_on > as_of:
                raise ProjectConflict("settlement predates the terms")
            refs[proposal.digest] = _cite(proposal.evidence)
            return proposal

        for milestone, (receipt, draft) in state.accepted.items():
            proposal = read(draft)
            lines = [item.fee for item in proposal.fees if item.milestone_id == milestone]
            if not lines or receipt.at.date() > as_of:
                raise ProjectConflict("settlement cannot value unpriced or future acceptance")
            fees.extend(lines)
            refs[f"acceptance:{milestone}"] = _cite(receipt.operation.evidence)
        if state.cancelled is not None:
            if state.cancelled.at.date() > as_of:
                raise ProjectConflict("settlement predates cancellation")
            refs["cancellation"] = _cite(state.cancelled.operation.evidence)
            if state.committed_draft is not None:
                terms = read(state.committed_draft)
                outstanding = {row.milestone_id for row in terms.fees} - state.accepted.keys()
                if outstanding:
                    if terms.cancellation is None:
                        issues.append("unknown_cancellation_terms")
                    else:
                        fees.extend(terms.cancellation)
            else:
                issues.append("no_committed_cancellation_terms")
        totals = _summary(fees)
        return {
            "schema_version": VERSION, "kind": "settlement_estimate", "estimate_only": True,
            "revision": state.revision, "as_of": as_of.isoformat(), "cancelled": state.cancelled is not None,
            "accepted_milestones": sorted(state.accepted), "totals": totals, "artists": _share_rows(fees),
            "review": issues + _key_issues(totals), "citations": list(refs.values()),
        }

    def record_reconciliation(self, scope, manager, op_id, revision, sequence, as_of, evidence):
        estimate = self.settlement(scope, manager, as_of)
        return self.journal.append(scope, manager, Operation(
            op_id, sequence, revision, Step.RECONCILE, evidence, artifact=digest(estimate),
        ))


def manager_checklist(journal: ProjectJournal, scope: Scope, manager: str, *, remind_within=timedelta(days=2)):
    if not isinstance(remind_within, timedelta) or not timedelta(0) <= remind_within <= timedelta(days=30):
        raise ContractError("invalid project reminder interval")
    state = journal.read(scope, manager)
    now = journal.clock()
    rows = []
    for item in state.plan.milestones if state.plan else ():
        missing = [key for key in item.depends_on if key not in state.accepted]
        status = "pending"
        if item.id in state.accepted:
            status = "accepted"
        elif state.cancelled:
            status = "cancelled"
        elif item.id in state.delivered:
            status = "submitted"
        elif missing:
            status = "blocked"
        reminder = None
        if status not in {"accepted", "cancelled"}:
            if item.due_at < now:
                reminder = "overdue"
            elif item.due_at <= now + remind_within:
                reminder = "due_soon"
        rows.append({**item.to_wire(), "status": status, "unmet_dependencies": missing, "reminder": reminder})
    sources = (state.lead, state.plan_event, state.cancelled, *state.delivered.values(),
               *(event for event, _ in state.accepted.values()))
    return {
        "schema_version": VERSION, "kind": "manager_checklist", "project_id": scope.project,
        "project_revision": state.revision, "stage": state.stage.value, "timeline": rows,
        "citations": [_cite(event.operation.evidence) for event in sources if event],
    }
