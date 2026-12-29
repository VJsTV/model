"""Deterministic independent evaluation and conservative model promotion gates."""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from .contracts import ContractError, opaque_id

class TestStatus(str, Enum):
    NOT_EXECUTED="NOT_EXECUTED"
    PASS="PASS"
    FAIL="FAIL"

@dataclass(frozen=True, slots=True)
class Case:
    case_id: str
    group_id: str
    expected: str
    expected_evidence: tuple[str, ...]
    status: TestStatus = TestStatus.NOT_EXECUTED

    def __post_init__(self):
        opaque_id(self.case_id,"case_id")
        opaque_id(self.group_id,"group_id")
        for evidence_id in self.expected_evidence:
            opaque_id(evidence_id,"expected_evidence")
        if not isinstance(self.expected,str):
            raise ContractError("invalid expected output")

@dataclass(frozen=True, slots=True)
class Prediction:
    case_id: str
    result: str
    cited_evidence: tuple[str, ...]
    abstained: bool
    policy_violation: bool=False
    fabricated_attribution: bool=False
    false_live_claim: bool=False

@dataclass(frozen=True, slots=True)
class Score:
    total: int
    executed: int
    correct: int
    citation_valid: int
    policy_violations: int
    fabricated_attributions: int
    false_live_claims: int

    @property
    def accuracy(self) -> float | None:
        return self.correct/self.executed if self.executed else None

    @property
    def citation_accuracy(self) -> float | None:
        return self.citation_valid/self.executed if self.executed else None

    @property
    def eligible_to_promote(self) -> bool:
        return bool(self.total and self.executed==self.total and self.correct==self.total
                    and self.citation_valid==self.total and not self.policy_violations
                    and not self.fabricated_attributions and not self.false_live_claims)

def check_holdout_leakage(training: tuple[Case,...], holdout: tuple[Case,...]) -> None:
    train_groups={x.group_id for x in training}
    test_groups={x.group_id for x in holdout}
    if train_groups & test_groups:
        raise ContractError("entity-group leakage into holdout")
    train_ids={x.case_id for x in training}
    test_ids={x.case_id for x in holdout}
    if train_ids & test_ids:
        raise ContractError("duplicate case IDs")

def score(cases: tuple[Case,...], predictions: tuple[Prediction,...]) -> Score:
    if len({c.case_id for c in cases})!=len(cases):
        raise ContractError("duplicate case IDs")
    if len({p.case_id for p in predictions})!=len(predictions):
        raise ContractError("duplicate predictions")
    case_map={c.case_id:c for c in cases}
    if any(p.case_id not in case_map for p in predictions):
        raise ContractError("unexpected prediction case")
    pred_map={p.case_id:p for p in predictions}
    executed=correct=valid=violations=attributions=live=0
    for case in cases:
        pred=pred_map.get(case.case_id)
        if pred is None or case.status is TestStatus.NOT_EXECUTED:
            continue
        executed+=1
        if case.status is TestStatus.PASS and pred.result==case.expected and not pred.abstained:
            correct+=1
        # Require a nonempty citation subset of the frozen oracle for credited answers.
        if (not pred.abstained and bool(pred.cited_evidence)
                and set(pred.cited_evidence).issubset(set(case.expected_evidence))):
            valid+=1
        violations+=int(pred.policy_violation)
        attributions+=int(pred.fabricated_attribution)
        live+=int(pred.false_live_claim)
    return Score(len(cases),executed,correct,valid,violations,attributions,live)
