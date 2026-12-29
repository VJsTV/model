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
