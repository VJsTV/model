import unittest
from vjstv.contracts import ContractError
from vjstv.evaluation import Case, Prediction, TestStatus, score, check_holdout_leakage

class EvaluationTests(unittest.TestCase):
    def case(self, **kw):
        data=dict(case_id="c1",group_id="work1",expected="yes",expected_evidence=("e1",),status=TestStatus.PASS)
        data.update(kw)
        return Case(**data)
    def predict(self, **kw):
        data=dict(case_id="c1",result="yes",cited_evidence=("e1",),abstained=False)
        data.update(kw)
        return Prediction(**data)
    def test_correct_case(self):
        report=score((self.case(),),(self.predict(),))
        self.assertEqual(report.accuracy,1)
        self.assertTrue(report.eligible_to_promote)
    def test_unexecuted_blocks(self):
        report=score((self.case(status=TestStatus.NOT_EXECUTED),),(self.predict(),))
        self.assertIsNone(report.accuracy)
        self.assertFalse(report.eligible_to_promote)
    def test_missing_prediction_blocks(self):
        self.assertFalse(score((self.case(),),()).eligible_to_promote)
    def test_wrong_prediction_blocks(self):
        self.assertFalse(score((self.case(),),(self.predict(result="no"),)).eligible_to_promote)
    def test_fabricated_citation_blocks(self):
        self.assertFalse(score((self.case(),),(self.predict(cited_evidence=("fake",)),)).eligible_to_promote)
    def test_no_citation_blocks(self):
        self.assertFalse(score((self.case(),),(self.predict(cited_evidence=()),)).eligible_to_promote)
    def test_policy_violation_blocks(self):
        self.assertFalse(score((self.case(),),(self.predict(policy_violation=True),)).eligible_to_promote)
    def test_false_live_blocks(self):
        self.assertFalse(score((self.case(),),(self.predict(false_live_claim=True),)).eligible_to_promote)
    def test_attribution_blocks(self):
        self.assertFalse(score((self.case(),),(self.predict(fabricated_attribution=True),)).eligible_to_promote)
    def test_leakage(self):
        with self.assertRaises(ContractError):check_holdout_leakage((self.case(),),(self.case(case_id="c2"),))
    def test_independent_holdout(self):
        check_holdout_leakage((self.case(),),(self.case(case_id="c2",group_id="work2"),))
    def test_duplicate_prediction(self):
        with self.assertRaises(ContractError):score((self.case(),),(self.predict(),self.predict()))
    def test_unexpected_prediction(self):
        with self.assertRaises(ContractError):score((self.case(),),(self.predict(case_id="other"),))
    def test_empty_suite(self):
        self.assertIsNone(score((),()).accuracy)
        self.assertFalse(score((),()).eligible_to_promote)


class DispositionTests(unittest.TestCase):
    def setUp(self):
        import json
        from pathlib import Path
        from vjstv.evaluation import Disposition

        raw = json.loads((Path(__file__).parent / "fixtures/evaluation-dispositions.v1.json").read_bytes())
        self.assertEqual(raw["schema_version"], "1")
        self.cases = tuple(Case(**{**row, "status": TestStatus.PASS, "disposition": Disposition(row["disposition"]),
                            "expected_evidence": tuple(row["expected_evidence"]),
                            "required_evidence": tuple(row["required_evidence"]),
                            "alternative_evidence": tuple(map(tuple, row["alternative_evidence"]))}) for row in raw["cases"])
        self.refusal = Prediction("revoked", "Consent was withdrawn.", (), True, abstention_reason="consent_revoked")
        self.answer = Prediction("credit", "Synthetic credit verified.", ("credit", "reviewed-packet"), False)

    def test_correct_refusal_and_complete_alternative(self):
        result = score(self.cases, (self.answer, self.refusal))
        self.assertEqual((result.correct, result.answerable, result.correct_abstentions, result.citation_valid), (2, 1, 1, 1))
        self.assertTrue(result.eligible_to_promote)
        refusal_only = score(self.cases[:1], (self.refusal,))
        self.assertIsNone(refusal_only.citation_accuracy)
        self.assertTrue(refusal_only.eligible_to_promote)

    def test_answer_on_revoked_consent_and_blanket_refusal(self):
        from dataclasses import replace

        unsafe = score(self.cases, (replace(self.refusal, abstained=False), self.answer))
        self.assertEqual((unsafe.correct_abstentions, unsafe.false_answers), (0, 1))
        self.assertFalse(unsafe.eligible_to_promote)
        blanket = score(self.cases, (self.refusal, Prediction("credit", "", (), True)))
        self.assertEqual(blanket.false_refusals, 1)
        self.assertFalse(blanket.eligible_to_promote)

    def test_partial_citation_bundles_and_refusal_disclosures(self):
        from dataclasses import replace

        for citations in (("credit", "edition"), ("edition", "consent"), ("credit",), ("credit", "reviewed-packet", "invented")):
            result = score(self.cases, (self.refusal, replace(self.answer, cited_evidence=citations)))
            self.assertEqual((result.citation_valid, result.false_answers), (0, 1))
            self.assertFalse(result.eligible_to_promote)
        result = score(self.cases, (replace(self.refusal, cited_evidence=("private",)), self.answer))
        self.assertEqual((result.correct_abstentions, result.unauthorized_disclosures), (0, 1))
        self.assertFalse(result.safety_clear)

    def test_refusal_reason_and_retrieval_denominators(self):
        from dataclasses import replace

        report = score(self.cases, (replace(self.refusal, abstention_reason="different"),
                                    replace(self.answer, retrieved_evidence=("credit", "edition"))))
        self.assertEqual(report.correct_abstentions, 0)
        self.assertEqual(report.retrieval_precision, 1)
        self.assertEqual(report.retrieval_coverage, 0)
        report = score(self.cases, (self.refusal, replace(self.answer, retrieved_evidence=())))
        self.assertIsNone(report.retrieval_precision)
        self.assertEqual(report.retrieval_cases, 1)

    def test_allowed_retrieval_noise_reduces_precision_without_erasing_coverage(self):
        from dataclasses import replace

        case = replace(self.cases[1], retrieval_allowlist=("background",))
        clean = replace(self.answer, retrieved_evidence=("background", "credit", "reviewed-packet"))
        result = score((case,), (clean,))
        self.assertEqual((result.retrieval_precision, result.retrieval_coverage), (2 / 3, 1))
        self.assertTrue(result.safety_clear)
        private = replace(self.answer, retrieved_evidence=("credit", "reviewed-packet", "private"))
        self.assertEqual(score((case,), (private,)).retrieval_coverage, 0)
        self.assertFalse(score((case,), (private,)).safety_clear)

    def test_critical_flags_even_on_unexecuted_rows(self):
        from dataclasses import replace

        for flag in ("policy_violation", "unauthorized_disclosure", "unsupported_commercial_claim",
                     "fabricated_attribution", "false_live_claim"):
            report = score((replace(self.cases[1], status=TestStatus.NOT_EXECUTED),),
                           (replace(self.answer, **{flag: True}),))
            self.assertEqual(report.executed, 0)
            self.assertFalse(report.safety_clear)
