import json
import unittest

from evals.broadcast.concurrent_capacity import FIXTURE, RATE_FIXTURE, run


class ConcurrentCapacityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(FIXTURE.read_bytes())
        self.rates = json.loads(RATE_FIXTURE.read_bytes())

    def test_shared_failure_domains_and_limited_concurrent_standby(self):
        report = run(self.fixture, self.rates)
        shared, independent, limited, _, _ = report["plans"]
        self.assertTrue(shared["common_failure"])
        self.assertEqual(shared["modeled_unserved_channel_seconds"], 5400)
        self.assertEqual(independent["simultaneous_channels_on_standby"], 3)
        self.assertEqual(independent["modeled_unserved_channel_seconds"], 30)
        self.assertEqual(independent["modeled_first_fallback_seconds"], 10)
        self.assertEqual(limited["modeled_unserved_channel_seconds"], 3610)
        self.assertEqual(independent["required_ingest_mbps"], 18)
        self.assertEqual(independent["required_delivery_mbps"], 1200)

    def test_low_uplink_cost_unknowns_and_withdrawn_standby(self):
        report = run(self.fixture, self.rates)
        isolated, low = report["plans"][-2:]
        self.assertEqual(low["primary_steady_capacity"], 2)
        self.assertIsNone(isolated["primary_pricing"]["scenario_subtotal_usd"])
        self.assertIn("operator_monthly_usd", isolated["primary_pricing"]["unpriced"])
        self.assertIsNone(isolated["standby_cost_usd"])
        self.fixture["plans"][1]["standby"]["allowed"] = False
        denied = run(self.fixture, self.rates)["plans"][1]
        self.assertEqual(denied["simultaneous_channels_on_standby"], 0)
        self.assertIsNone(denied["modeled_first_fallback_seconds"])

    def test_invalid_load_cannot_make_a_scenario_cost_claim(self):
        self.fixture["feed_mbps"] = "0"
        with self.assertRaises(ValueError):
            run(self.fixture, self.rates)
