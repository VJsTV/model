import unittest
from vjstv.contracts import EvidenceRef, ModelRequest, SourceRef, TraceOutcome, Visibility
from vjstv.gateway import OfflineGateway
from vjstv.index import EvidenceIndex


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.index = EvidenceIndex()
        self.ref = EvidenceRef("fixture-one", "revision-1", "local#L1", Visibility.PUBLIC, True)
        self.index.upsert(self.ref, "A heartbeat does not prove playable media")

    def tearDown(self):
        self.index.close()

    def test_search_and_citation(self):
        result = self.index.search("heartbeat")
        self.assertEqual(len(result), 1)
        out = OfflineGateway(self.index).answer(ModelRequest("Explain", "trace-one", (self.ref.evidence_id,)))
        self.assertFalse(out.abstained)
        self.assertEqual(out.citations, ("fixture-one",))

    def test_unknown_abstains(self):
        out = OfflineGateway(self.index).answer(ModelRequest("Explain", "trace-one", ("missing",)))
        self.assertTrue(out.abstained)

    def test_trace_pins_only_the_revision_used_in_the_answer(self):
        gateway = OfflineGateway(self.index)
        request = ModelRequest("Explain", "trace-one", ("fixture-one",))
        result, trace = gateway.answer_with_trace(request)
        self.assertEqual(trace.trace_id, result.trace_id)
        self.assertEqual(trace.outcome, TraceOutcome.GROUNDED)
        self.assertEqual(trace.sources, (SourceRef("fixture-one", "revision-1"),))

        self.index.remove("fixture-one")
        result, trace = gateway.answer_with_trace(request)
        self.assertTrue(result.abstained)
        self.assertEqual(trace.trace_id, result.trace_id)
        self.assertEqual(trace.outcome, TraceOutcome.EVIDENCE_DENIED)
        self.assertEqual(trace.sources, ())

    def test_mixed_unknown_abstains(self):
        out = OfflineGateway(self.index).answer(ModelRequest("Explain", "trace-one", ("fixture-one", "missing")))
        self.assertTrue(out.abstained)

    def test_revoked_evidence_abstains(self):
        self.index.remove("fixture-one")
        out = OfflineGateway(self.index).answer(ModelRequest("Explain", "trace-one", ("fixture-one",)))
        self.assertTrue(out.abstained)

    def test_revision_invalidates_previous_text(self):
        changed = EvidenceRef("fixture-one", "revision-2", "local#L2", Visibility.PUBLIC, True)
        self.index.upsert(changed, "Different statement with a revision")
        self.assertEqual(self.index.lookup("fixture-one")[0].source_revision, "revision-2")
        self.assertEqual(len(self.index.search("heartbeat")), 0)

    def test_restricted_denied(self):
        with self.assertRaises(PermissionError):
            self.index.upsert(EvidenceRef("private", "revision-1", "local", Visibility.PRIVATE, True), "private material")

    def test_unreviewed_denied(self):
        with self.assertRaises(PermissionError):
            self.index.upsert(EvidenceRef("draft", "revision-1", "local", Visibility.PUBLIC, False), "unverified")

    def test_fts_injection_safe(self):
        self.assertEqual(self.index.search('" OR (boom*'), [])

    def test_empty_query_safe(self):
        self.assertEqual(self.index.search(""), [])
