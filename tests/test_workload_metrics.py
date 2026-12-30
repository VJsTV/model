import json
import unittest
from unittest.mock import patch

from vjstv.metrics.host import _nvidia
from vjstv.metrics.telemetry import BrokerMetrics


class WorkloadMetricsTests(unittest.TestCase):
    def test_integrates_slot_and_waiting_queue_over_time(self):
        now = 0
        stats = BrokerMetrics(clock=lambda: now)
        stats.accepted()
        stats.started()
        now = 1
        stats.accepted()
        stats.rejected("queue_saturated")
        now = 2
        stats.finished("completed", 0, 2000, {"worker_cpu_ms":900, "output_tokens":6, "prompt":"sensitive"})
        stats.started()
        now = 3
        stats.finished("cancelled", 1000, 1000, {})
        now = 4
        report = stats.snapshot()
        self.assertEqual(report["worker_slot_utilization"], .75)
        self.assertEqual(report["mean_queue_depth"], .25)
        self.assertEqual(report["peak_queue_depth"], 1)
        self.assertEqual(report["outcomes"], {"completed":1,"cancelled":1,"queue_saturated":1})
        self.assertEqual(report["metrics"]["queue_wait_ms"]["p95"], 1000)
        self.assertEqual(report["totals"], {"worker_cpu_ms":900,"output_tokens":6})
        self.assertNotIn("sensitive", json.dumps(report))

    def test_gpu_unknown_and_numerical_samples_only(self):
        self.assertIsNone(_nvidia(None))
        with patch("vjstv.metrics.host._run", return_value="1024, 256, 20\n2048, N/A, N/A\n"):
            devices = _nvidia("fixture")
        self.assertEqual(devices[0]["vram_used_bytes"], 256 * 1024**2)
        self.assertEqual(devices[0]["gpu_utilization_pct"], 20)
        self.assertIsNone(devices[1]["vram_used_bytes"])
