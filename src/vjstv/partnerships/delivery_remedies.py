"""Read-only, evidence-bound sponsor make-good and credit review drafts."""
from dataclasses import dataclass, replace
from enum import StrEnum
import re

from ..contracts import ContractError, EvidenceRef
from .delivery import Medium, Outcome, Report, Scope, _citations, _count, _digest, _hash, _ids, _pin, _proof, _yes


class RemedyKind(StrEnum):
    REPLACEMENT = "replacement_placement"
    CREDIT = "credit_estimate"


@dataclass(frozen=True, slots=True)
class CreditTerms:
    obligation_id: str
    creative_digest: str
    campaign_revision: int
    currency: str
    per_unit_minor: int
    maximum_minor: int
    evidence: EvidenceRef

    def __post_init__(self):
        _ids(self.obligation_id)
        _digest(self.creative_digest)
        _count(self.campaign_revision, 999999, 1)
        _count(self.per_unit_minor)
        _count(self.maximum_minor)
        _proof(self.evidence)
        if not isinstance(self.currency, str) or re.fullmatch(r"[A-Z]{3}", self.currency) is None or (
            self.currency in {"XXX", "XTS"}
        ):
            raise ContractError("credit terms need explicit currency")


@dataclass(frozen=True, slots=True)
class Replacement:
    placement_id: str
    capacity_revision: str
    creative_digest: str
    medium: Medium
    territory: str
    units: int
    evidence: EvidenceRef

    def __post_init__(self):
        _ids(self.placement_id, self.capacity_revision)
        _digest(self.creative_digest)
        _count(self.units, low=1)
        _proof(self.evidence)
        if (not isinstance(self.medium, Medium) or not isinstance(self.territory, str)
                or re.fullmatch(r"[A-Z]{2}", self.territory) is None):
            raise ContractError("invalid replacement placement")


@dataclass(frozen=True, slots=True)
class Proposal:
    report_digest: str
    obligation_id: str
    prepared_by: str
    kind: RemedyKind
    units_micros_or_renders: int
    reference: EvidenceRef
    currency: str | None = None
    estimate_minor: int | None = None
    replacement: Replacement | None = None

    def __post_init__(self):
        _digest(self.report_digest)
        _ids(self.obligation_id, self.prepared_by)
        _count(self.units_micros_or_renders, 10**15, 1)
        _proof(self.reference)
        if self.kind is RemedyKind.CREDIT:
            _count(self.estimate_minor)
            if (not isinstance(self.currency, str) or re.fullmatch(r"[A-Z]{3}", self.currency) is None
                    or self.currency in {"XXX", "XTS"} or self.replacement is not None):
                raise ContractError("invalid credit estimate")
        elif self.kind is RemedyKind.REPLACEMENT:
            if not isinstance(self.replacement, Replacement) or self.currency is not None or self.estimate_minor is not None:
                raise ContractError("invalid replacement review")
        else:
            raise ContractError("unsupported delivery remedy")

    @property
    def digest(self):
        target = self.replacement
        return _hash({
            "report": self.report_digest, "obligation": self.obligation_id, "kind": self.kind.value,
            "prepared_by": self.prepared_by,
            "units": self.units_micros_or_renders, "currency": self.currency, "estimate": self.estimate_minor,
            "replacement": None if target is None else {
                "placement": target.placement_id, "revision": target.capacity_revision, "creative": target.creative_digest,
                "medium": target.medium.value, "territory": target.territory, "units": target.units,
            },
            "reference": _pin(self.reference),
        })


class RemedyReview:
    """Only estimate confirmed shortfalls against owner-supplied terms."""

    def __init__(self, *, authorize, report_current, evidence_current, replacement_current, verified_terms, verify_review):
        self.authorize, self.report_current, self.evidence_current = authorize, report_current, evidence_current
        self.replacement_current, self.verified_terms, self.verify_review = replacement_current, verified_terms, verify_review

    def _result(self, scope, report, obligation_id):
        if (not isinstance(scope, Scope) or not isinstance(report, Report)
                or (scope.tenant, scope.campaign) != (report.scope.tenant, report.scope.campaign)
                or not _yes(self.authorize, scope, report.campaign_revision)
                or not _yes(self.report_current, scope, report)):
            raise PermissionError("delivery remedy review unavailable")
        item = next((row for row in report.results if row.obligation.binding.obligation == obligation_id), None)
        if item is None or item.outcome is not Outcome.MISSED or item.confirmed_missed <= 0:
            raise ContractError("a remedy requires a confirmed shortfall")
        return item

    def credit(self, scope, report, terms: CreditTerms):
        result = self._result(scope, report, terms.obligation_id)
        if ((terms.campaign_revision, terms.creative_digest) !=
                (report.campaign_revision, result.obligation.creative_digest)
                or not _yes(self.evidence_current, scope, terms.evidence)
                or not _yes(self.verified_terms, scope, result.obligation, terms)):
            raise PermissionError("reviewed credit terms unavailable")
        denominator = 1_000_000 if result.obligation.binding.medium is Medium.CHANNEL else 1
        amount = min(terms.maximum_minor, terms.per_unit_minor * result.confirmed_missed // denominator)
        return Proposal(report.fingerprint, terms.obligation_id, scope.principal, RemedyKind.CREDIT,
                        result.confirmed_missed, terms.evidence, terms.currency, amount)

    def replacement(self, scope, report, obligation_id, candidate: Replacement):
        result = self._result(scope, report, obligation_id)
        binding = result.obligation.binding
        scaled = candidate.units * (1_000_000 if candidate.medium is Medium.CHANNEL else 1)
        if ((candidate.medium, candidate.territory, candidate.creative_digest)
                != (binding.medium, binding.territory, result.obligation.creative_digest)
                or scaled > result.confirmed_missed or not _yes(self.evidence_current, scope, candidate.evidence)
                or not _yes(self.replacement_current, scope, result.obligation, candidate)):
            raise PermissionError("replacement placement lacks a current compatible review")
        return Proposal(report.fingerprint, obligation_id, scope.principal, RemedyKind.REPLACEMENT,
                        scaled, candidate.evidence, replacement=candidate)

    def review(self, scope, report, proposal, evidence, *, terms=None):
        result = self._result(scope, report, proposal.obligation_id)
        _proof(evidence)
        if (proposal.report_digest != report.fingerprint or proposal.prepared_by == scope.principal
                or proposal.units_micros_or_renders > result.confirmed_missed
                or not _yes(self.evidence_current, scope, proposal.reference)
                or not _yes(self.evidence_current, scope, evidence)):
            raise PermissionError("independent remedy review unavailable")
        if proposal.kind is RemedyKind.CREDIT:
            if not isinstance(terms, CreditTerms):
                raise PermissionError("credit terms unavailable")
            current = self.credit(scope, report, terms)
        else:
            current = self.replacement(scope, report, proposal.obligation_id, proposal.replacement)
        if replace(current, prepared_by=proposal.prepared_by).digest != proposal.digest:
            raise PermissionError("delivery remedy needs current terms and clearance")
        if not _yes(self.verify_review, scope, proposal.digest, evidence):
            raise PermissionError("independent remedy review unavailable")
        return {
            "schema_version": "1", "kind": proposal.kind.value, "status": "reviewed_proposal",
            "campaign_id": scope.campaign, "obligation_id": proposal.obligation_id,
            "proposal_digest": proposal.digest, "report_digest": report.fingerprint,
            "measure": "microseconds" if result.obligation.binding.medium is Medium.CHANNEL else "page_renders",
            "replacement_units_or_credit_basis": proposal.units_micros_or_renders,
            "currency": proposal.currency, "estimate_minor": proposal.estimate_minor,
            "replacement_placement": proposal.replacement.placement_id if proposal.replacement else None,
            "citations": _citations((*result.sources, _pin(proposal.reference), _pin(evidence))),
        }
