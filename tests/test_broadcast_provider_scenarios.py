from dataclasses import replace
from decimal import Decimal
import json
import unittest

from evals.broadcast.provider_scenarios import FIXTURE, RouteMetrics, Workload, review_route, run


class ProviderScenarioTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(FIXTURE.read_bytes())
        self.report = run(self.fixture)

    def test_event_and_continuous_channel_sensitivity(self):
        scenarios = self.report["workloads"]
        expected = {
            "two-hour-event": (12000, "17"),
            "two-hour-event-high-audience": (120000, "125"),
            "two-hour-event-no-recording": (12000, "12"),
            "three-channel-30-day-window": (12960000, "13115"),
            "three-channel-full-30-day-retention": (12960000, "13610"),
        }
        for name, (viewers, subtotal) in expected.items():
            with self.subTest(name=name):
                row = scenarios[name]
                self.assertEqual(row["volumes"]["primary_viewer_minutes"], viewers)
                self.assertEqual(
                    row["primary_video_costs"]["cloudflare-stream"]["documented_subtotal_usd"],
                    Decimal(subtotal),
                )
        missing = scenarios["two-hour-event"]["primary_video_costs"]["youtube-live"]
        self.assertIsNone(missing["documented_subtotal_usd"])
        self.assertIn("delivery", missing["missing_video_rates"])

    def test_failover_reassigns_viewer_demand_and_preserves_input_attempt(self):
        row = self.report["workloads"]["two-hour-event-failed-primary"]
        self.assertEqual(row["volumes"]["primary_source_minutes"], 120)
        self.assertEqual(row["volumes"]["fallback_source_minutes"], 30)
        self.assertEqual(row["volumes"]["primary_viewer_minutes"], 9000)
        self.assertEqual(row["volumes"]["fallback_viewer_minutes"], 3000)
        self.assertEqual(row["fallback"]["route"], "isolated-ffmpeg-cdn")
        self.assertIsNone(row["fallback"]["video_costs"]["documented_subtotal_usd"])

    def test_low_bandwidth_and_withdrawn_replay(self):
        rows = self.report["workloads"]
        low = rows["two-hour-event-low-bandwidth"]["volumes"]
        normal = rows["two-hour-event"]["volumes"]
        self.assertEqual(low["primary_viewer_minutes"], normal["primary_viewer_minutes"])
        self.assertEqual(low["primary_delivery_gb"], Decimal("108"))
        self.assertEqual(normal["primary_delivery_gb"], Decimal("360"))
        blocked = rows["two-hour-event-expired-replay-grant"]["volumes"]
        self.assertEqual(blocked["replay_viewer_minutes_blocked"], 3000)
        self.assertEqual(blocked["primary_viewer_minutes"], 12000)
        allowed = replace(Workload(**self.fixture["workloads"]["two-hour-event-expired-replay-grant"]),
                          replay_authorized=True)
        self.assertEqual(allowed.volumes()["primary_viewer_minutes"], 15000)

    def test_review_requires_evidence_authority_and_a_measured_gain(self):
        self.assertEqual(self.report["synthetic_decision"], "OFFLINE_PILOT_ONLY")
        review = self.fixture["synthetic_route_review"]
        baseline = RouteMetrics(**review["baseline"])
        candidate = RouteMetrics(**review["candidate"])
        args = {
            **review["gate"], "paired_on_target_routes": True, "fallback_verified": True,
            "full_cost_reviewed": True, "owner_approved": True,
        }
        self.assertEqual(review_route(baseline, candidate, **args), "ELIGIBLE_FOR_MIGRATION_REVIEW")
        self.assertEqual(
            review_route(baseline, candidate, **{**args, "authorized": False}),
            "STAY_RIGHTS_OR_TERRITORY_UNRESOLVED",
        )
        self.assertEqual(
            review_route(baseline, candidate, **{**args, "fallback_verified": False}),
            "STAY_REVIEW_INCOMPLETE",
        )
        worse = replace(candidate, startup_p95_seconds="10")
        self.assertEqual(review_route(baseline, worse, **args), "STAY_IMPROVEMENT_UNVERIFIED")

    def test_invalid_budget_dimensions_are_rejected(self):
        scenario = Workload(**self.fixture["workloads"]["two-hour-event"])
        for field, value in (("delivered_mbps", "NaN"), ("fallback_source_minutes", 121), ("channels", 0)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                replace(scenario, **{field: value})
        with self.assertRaises(ValueError):
            RouteMetrics("0.99", "0.95", "1", "1", "1", "1")
