import json
import unittest

from evals.agency.project_workflow_replay import FIXTURE, run


class AgencyManagerWorkflowTests(unittest.TestCase):
    def test_staffing_approvals_and_partial_delivery_follow_current_evidence(self):
        expected = json.loads(FIXTURE.read_bytes())["expected"]
        report = run()
        lead = report["discovery"]
        self.assertTrue(report["simulation_only"])
        self.assertEqual([row["field"] for row in lead["brief"]["questions"]], expected["missing_brief_fields"])
        self.assertTrue(all(row["citations"] for row in lead["brief"]["questions"]))
        self.assertTrue(lead["discovery"]["facets"]["artistic_terms"])
        recommendation, = report["artist_opportunities"]["recommendations"]
        self.assertEqual(recommendation["project_id"], lead["project_id"])
        self.assertTrue(all(row["citations"] for row in recommendation["reasons"]))
        team = report["client_staffing_for_manager"]["teams"][0]
        self.assertTrue(team["complete"])
        self.assertEqual(sorted(row["artist_id"] for row in team["assignments"]), expected["staffed_people"])
        expensive = next(row for row in report["client_staffing_for_manager"]["rejected"]
                         if row["artist_id"] == "artist-gb" and row["seat_id"] == "mapping-1")
        self.assertTrue(any(row["code"] == "budget" and row["decision"] == "DENY" for row in expensive["issues"]))
        for blocked in ("staffing_without_approved_venue_equipment", "staffing_during_tour_conflict"):
            self.assertEqual(report[blocked]["unfilled_roles"], ["mapping-1"])
            self.assertTrue(all(not row["complete"] for row in report[blocked]["teams"]))

        self.assertEqual(report["change_order"]["changed_fields"], expected["revised_fields"])
        self.assertTrue(report["change_order"]["prior_outputs_stale"])
        self.assertTrue(report["old_lead_invalidated"])
        self.assertTrue(report["stale_approval_blocked"])
        self.assertTrue(report["mandate_revocation_blocked"])
        draft = report["client_draft"]
        self.assertEqual(draft["project_revision"], 2)
        self.assertNotEqual(draft["deliverables"], report["initial_client_draft"]["deliverables"])
        self.assertEqual(draft["estimated_total"], [{"currency": "EUR", "minor_units": expected["first_proposal_total_minor"]}])
        self.assertEqual(set(draft), {"schema_version", "kind", "project_id", "project_revision", "valued_on",
                                      "deliverables", "estimated_total", "citations"})
        self.assertNotIn("artist-", json.dumps(draft))
        estimate = report["private_compensation_estimate"]
        self.assertEqual(estimate["totals"][0]["agency_commission_minor"], 16_000)
        self.assertEqual(estimate["totals"][0]["artist_net_minor"], 144_000)
        receipts = report["approval_receipts"]
        self.assertEqual({row["reviewer"] for row in receipts}, {*expected["staffed_people"], "reviewer", "client"})
        self.assertTrue(all(row["project_revision"] == 2 and row["proposal_digest"] == estimate["proposal_digest"]
                            and row["evidence"]["reviewed"] for row in receipts))
        timeline = report["manager_checklist"]["timeline"]
        self.assertIn("venue-media-server", timeline[0]["checks"])
        self.assertEqual(timeline[1]["unmet_dependencies"], ["installation"])
        partial = report["private_partial_settlement"]
        self.assertTrue(partial["cancelled"])
        self.assertEqual(partial["accepted_milestones"], ["installation"])
        self.assertEqual(partial["totals"][0]["client_charge_minor"], expected["recognized_partial_minor"])
        self.assertTrue(partial["citations"])
