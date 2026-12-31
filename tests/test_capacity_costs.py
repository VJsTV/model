from decimal import Decimal
import json
from pathlib import Path
from time import monotonic
import unittest

from vjstv.contracts import ContractError
from vjstv.metrics.capacity import Resources, Workload, WorkloadScheduler, estimate_capacity
from vjstv.metrics.costs import Scenario

FIXTURE = Path(__file__).resolve().parents[1] / "evals/capacity/planning-scenario.v1.json"


class CostScenarioTests(unittest.TestCase):
    def inputs(self):
        return json.loads(FIXTURE.read_bytes())["cost_scenario"]

    def test_reference_counters_storage_and_unknown_total(self):
        report = Scenario.parse(self.inputs()).calculate()
        self.assertEqual(report["audience_scenario"], {"viewer_minutes":"12000","delivery_gb":"270"})
        self.assertEqual(report["operations"]["channel_hours"], "2160")
        self.assertEqual(report["operations"]["attempts"], "18900")
        self.assertEqual(report["retention"], {"stored_gb_steady_state":"172.90","billed_gb_months":"173"})
        self.assertEqual(report["groups"]["inference"]["lines"][1]["rate"], "20")
        self.assertEqual(report["groups"]["broadcast_encoding"]["worker_hours"], "1086")
        self.assertIsNone(report["estimated_total"])

    def test_retry_costs_and_zero_traffic(self):
        raw = self.inputs()
        original = Scenario.parse(raw).calculate()
        raw["quantities"]["retry_requests"] = 0
        raw["quantities"]["retry_channel_hours"] = 0
        no_retries = Scenario.parse(raw).calculate()
        for profile in ("inference","broadcast_encoding"):
            self.assertLess(Decimal(no_retries["groups"][profile]["total"]),Decimal(original["groups"][profile]["total"]))
        raw["quantities"].update(full_viewers=0, delivery_mbps=None, requests=0, seconds_per_request=None)
        zero = Scenario.parse(raw).calculate()
        self.assertEqual(zero["audience_scenario"]["delivery_gb"], "0")
        self.assertEqual(zero["groups"]["storage_delivery"]["lines"][1]["cost"], "0")
        self.assertEqual(zero["groups"]["inference"]["worker_hours"], "0")
        self.assertGreater(Decimal(zero["groups"]["inference"]["total"]),0)  # Dedicated hardware still idles.

    def test_currency_mismatch_future_prices_and_unmeasured_compute(self):
        raw = self.inputs()
        raw["rates"]["energy_kwh"]["currency"] = "EUR"
        with self.assertRaisesRegex(ContractError,"currency mismatch"):
            Scenario.parse(raw)
        raw["rates"]["energy_kwh"].update(currency="USD", effective_on="2027-01-01")
        raw["quantities"]["seconds_per_request"] = None
        result = Scenario.parse(raw).calculate()
        self.assertIsNone(result["groups"]["inference"]["total"])
        self.assertEqual(result["groups"]["inference"]["capacity_state"], "unknown")
        self.assertIsNone(result["groups"]["broadcast_encoding"]["lines"][0]["rate"])


class SchedulingTests(unittest.TestCase):
    def test_parallel_workers_bound_by_vram_and_unknown_throughput(self):
        host = Resources(4000,800,400)
        request = Resources(1000,200,300)
        report = estimate_capacity(host,request,slots=6,service_seconds=2,target_occupancy="0.5",
                                   offered_requests_per_hour=1000)
        self.assertEqual((report.parallel_workers,report.limiting_resources), (1,("vram",)))
        self.assertEqual(report.planned_requests_per_hour,900)
        self.assertFalse(report.within_target)
        unknown = estimate_capacity(host,request,slots=6,service_seconds=None,target_occupancy="0.5")
        self.assertIsNone(unknown.planned_requests_per_hour)

    def test_failure_frees_resources_without_reviving_reserved_budget(self):
        demand = Workload(Resources(2000,300,100),64,Decimal("0.10"),"USD")
        scheduler = WorkloadScheduler(Resources(2000,400,200),{"text":demand},slots=2,budget="0.20",currency="USD")
        with self.assertRaisesRegex(RuntimeError,"fixture"):
            with scheduler.admit("text",64,monotonic()+1) as first:
                self.assertTrue(first.allowed)
                with scheduler.admit("text",64,monotonic()+1) as concurrent:
                    self.assertEqual(concurrent.reason,"resource_exhausted")
                raise RuntimeError("fixture failure")
        self.assertEqual(scheduler.snapshot()["free_ram_bytes"],400)
        with scheduler.admit("text",64,monotonic()+1) as okay:
            self.assertTrue(okay.allowed)
        with scheduler.admit("text",64,monotonic()+1) as blocked:
            self.assertEqual(blocked.reason,"budget_exhausted")
        self.assertEqual(scheduler.snapshot()["reserved_cost"], "0.20")

    def test_unknown_cost_or_expired_work_halts_before_dispatch(self):
        demand = Workload(Resources(1000,1024,0),64,None,"USD")
        scheduler = WorkloadScheduler(Resources(4000,4096,0),{"text":demand},slots=4,budget=2,currency="USD")
        for tokens, deadline, reason in ((64,monotonic()+1,"cost_unknown"),(80,monotonic()+1,"workload_limit"),
                                        (64,monotonic()-1,"deadline")):
            with scheduler.admit("text",tokens,deadline) as admission:
                self.assertFalse(admission.allowed)
                self.assertEqual(admission.reason,reason)
        self.assertEqual(scheduler.snapshot()["reserved_cost"],"0")
