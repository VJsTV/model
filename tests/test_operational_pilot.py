import json
import unittest

from examples.agency.pilot import ROOT, VARIANTS, recipient_view, run
from examples.agency.pilot_checks import check


class OperationalPilotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reports = {variant: run(variant) for variant in VARIANTS}

    def test_frozen_operational_expectations_and_repeatability(self):
        check(tuple(self.reports.values()), ROOT / "pilot-expected.v1.json")
        self.assertEqual(self.reports["baseline"], run("baseline"))
        changed = self.reports["changed_date"]["review_record"]
        self.assertNotEqual(changed["project_brief"]["revision"], changed["new_brief"]["revision"])
        self.assertTrue(all(approval["operation"]["revision"] == 1 for approval in changed["project_approvals"]))
        conflict = self.reports["contradictory_evidence"]["review_record"]
        budget = next(question for question in conflict["questions"] if question["field"] == "budget")
        self.assertEqual(budget["code"], "conflicting_sources")
        self.assertEqual({ref["evidence_id"] for ref in budget["citations"]}, {"client-brief", "contradiction"})
        self.assertNotIn("review_record", self.reports["unavailable_model"])

    def test_role_projections_keep_independent_views_and_unknown_audience(self):
        baseline = self.reports["baseline"]
        artist = recipient_view(baseline, "artist")["report"]
        self.assertEqual(artist["settlement"]["artist"], artist["artist_id"])
        self.assertTrue(artist["portfolio"]["clips"][0]["citations"])
        manager = recipient_view(baseline, "manager")["report"]
        self.assertNotIn("engineering", manager["agent_reviews"])
        self.assertTrue(baseline["agent_views"]["engineering"]["draft"]["findings"])
        self.assertEqual(manager["agent_reviews"]["packages"]["status"], "queued_for_review")
        client = recipient_view(baseline, "client")["report"]
        sponsor = recipient_view(self.reports["partial_broadcast"], "sponsor")["report"]
        self.assertNotIn("artist_net_minor", json.dumps((client, sponsor)))
        self.assertNotIn("creative_digest", json.dumps(sponsor["delivery"]))
        obligations = {row["medium"]: row for row in sponsor["delivery"]["obligations"]}
        channel, site = obligations["channel"], obligations["website"]
        self.assertEqual((channel["promised"], channel["verified_playable_seconds"]), ("25", "15"))
        self.assertEqual(site["verified_page_renders"], 1)
        self.assertIsNone(site["measurable_impressions"])
        self.assertIsNone(site["measured_unique_people"])
        self.assertIsNone(recipient_view(self.reports["revoked_consent"], "sponsor")["report"])
