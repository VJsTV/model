import unittest
from vjstv.drive import ResearchRecord, RightsState, ResearchState, TestState, FakeDrive, AdmissionRegister
from vjstv.contracts import ContractError

class ResearchTests(unittest.TestCase):
    def record(self, **kw):
        values=dict(source_id="synthetic-research", revision="rev1", title="Synthetic R&D",
                    parent_id="synthetic-root", owner_scope="VJsTV")
        values.update(kw)
        return ResearchRecord(**values)

    def test_pagination_and_revision(self):
        reg=AdmissionRegister()
        self.assertEqual(reg.collect(FakeDrive([[self.record()], [self.record(revision="rev2")]])),2)
        self.assertEqual(reg.records["synthetic-research"].revision,"rev2")

    def test_admission_denied_by_default(self):
        reg=AdmissionRegister(); reg.collect(FakeDrive([[self.record()]]))
        self.assertFalse(reg.admit("synthetic-research","rev1",True))

    def test_revision_and_reviewer_required(self):
        reg=AdmissionRegister(); reg.collect(FakeDrive([[self.record(rights=RightsState.VERIFIED)]]))
        self.assertFalse(reg.admit("synthetic-research","wrong",True))
        self.assertFalse(reg.admit("synthetic-research","rev1",False))
        self.assertTrue(reg.admit("synthetic-research","rev1",True))
        self.assertFalse(reg.can_retrieve("synthetic-research","rev1"))
        self.assertTrue(reg.can_retrieve("synthetic-research","rev1",access="PRIVATE"))

    def test_withdrawal_irreversible_without_new_process(self):
        reg=AdmissionRegister();reg.collect(FakeDrive([[self.record(rights=RightsState.VERIFIED, access="PUBLIC")]]))
        self.assertTrue(reg.admit("synthetic-research","rev1",True))
        self.assertTrue(reg.can_retrieve("synthetic-research","rev1"))
        reg.withdraw("synthetic-research")
        self.assertFalse(reg.can_retrieve("synthetic-research","rev1"))
        self.assertFalse(reg.admit("synthetic-research","rev1",True))

    def test_cross_product_rejected(self):
        with self.assertRaises(ContractError): self.record(owner_scope="VJsMag")

    def test_empty_pages(self):
        reg=AdmissionRegister();self.assertEqual(reg.collect(FakeDrive([[], [self.record()]])),1)

    def test_unexecuted_test_is_distinct(self):
        self.assertIs(self.record().tests,TestState.NOT_EXECUTED)
        self.assertIs(self.record().state,ResearchState.REVIEW_PENDING)
