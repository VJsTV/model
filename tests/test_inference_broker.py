import base64
from hashlib import sha256
import json
from pathlib import Path
import socket
import tempfile
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from vjstv.contracts import EvidenceRef, ModelRequest, Visibility
from vjstv.index import EvidenceIndex
from vjstv.inference.broker import Broker
from vjstv.inference.client import Route, Router, health
from vjstv.inference.manifest import Bundle, Manifest
from vjstv.metrics.capacity import Resources, Workload, WorkloadScheduler
from vjstv.metrics.telemetry import BrokerMetrics
from vjstv.local_inference import InferencePolicy, LocalInferenceGateway, UnixTransport


def fixture_manifest(root, vectors=None, *, timeout_ms=1500):
    root.mkdir()
    data = {"vectors.json": json.dumps(vectors or {}).encode(), "LICENSE": b"Synthetic fixture for local tests.\n"}
    for path, body in data.items():
        (root / path).write_bytes(body)
    return {"schema_version": "1", "model_id": "fixture", "revision": "v1", "engine": "fixture",
            "target": "cpu", "model_path": ".", "capabilities": ["text", "coding", "reasoning", "vision", "speech", "embedding"],
            "purposes": ["engineering_answer", "portfolio_eval"], "packages": {}, "license_id": "LicenseRef-Synthetic",
            "license_review": "synthetic-owner-v1", "quantization": "fixture",
            "files": [{"path": path, "size": len(body), "sha256": sha256(body).hexdigest(),
                       "role": "license" if path == "LICENSE" else "fixture"} for path, body in data.items()],
            "limits": {"context_tokens": 4096, "output_tokens": 512, "timeout_ms": timeout_ms,
                       "cpu_threads": 1, "ram_mib": 256, "gpu_device": None, "gpu_memory_mib": 0,
                       "gpu_fraction_percent": 0, "gpu_layers": 0}}


class BrokerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.socket = self.root / "broker.sock"
        vectors = {
            "delay": {"sleep_ms": 1000, "output": "late"},
            "oom": {"failure": "out_of_memory"},
            "exit": {"failure": "worker_exit"},
            "vision": {"output": "blue square"},
            "speech": {"output": ""},
            "embedding": {"output": [0.2, 0.8]},
            "large": {"output": "X" * 1800},
            "audio": {"output": [0.6, 0.8]},
            '{"query":"geometric visuals","document":"A geometric loop"}': {"output": 1.25},
        }
        self.raw = fixture_manifest(self.root / "bundle", vectors)
        self.raw["capabilities"].extend(("audio_embedding", "rerank"))
        self.manifest = Manifest.parse(self.raw)
        self.bundle = Bundle(self.root / "bundle", self.manifest, self.manifest.digest)
        self.enabled = True
        self.approved = True
        self.admitted = True
        self.metrics = BrokerMetrics()
        try:
            self.broker = Broker(self.socket, self.bundle, enabled=lambda: self.enabled,
                                 approved=lambda _: self.approved, metrics=self.metrics)
        except PermissionError as exc:
            if exc.errno is not None:
                self.skipTest("environment denied private Unix socket operations")
            raise
        self.thread = Thread(target=self.broker.serve, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_broker)
        self.router = Router(tuple(Route(self.manifest, self.socket, capability, "portfolio_eval")
                                   for capability in self.manifest.capabilities),
                             admitted=lambda _: self.admitted, enabled=lambda: self.enabled)

    def stop_broker(self):
        self.broker.close()
        self.thread.join(2)
        self.assertFalse(self.thread.is_alive())
        self.assertFalse(self.socket.exists())

    def request(self, prompt="hello", **changes):
        return {"schema_version": "2", "op": "infer", "classification": "PUBLIC", "trace_id": "fixture-run",
                "model_digest": self.manifest.digest, "capability": "text", "purpose": "portfolio_eval",
                "prompt": prompt, "output_tokens": 256, "timeout_ms": 1400,
                "media": None, "output_schema": None, "functions": {}, **changes}

    def gateway(self):
        index = EvidenceIndex()
        self.addCleanup(index.close)
        index.upsert(EvidenceRef("synthetic:heartbeat", "1", "fixture#L1", Visibility.PUBLIC, True),
                     "A heartbeat reports the scheduler tick.")
        return LocalInferenceGateway(index, UnixTransport(str(self.socket)), InferencePolicy(self.manifest.digest),
                                     lambda *_: True, enabled=lambda: self.enabled,
                                     admitted_purposes=("engineering_answer",))

    def test_existing_gateway_and_health(self):
        self.assertEqual(self.socket.stat().st_mode & 0o777, 0o600)
        diagnostic = health(self.socket)
        self.assertEqual(diagnostic["status"], "preflight_passed")
        self.assertFalse(diagnostic["inference_tested"])
        gateway = self.gateway()
        receipt = gateway.answer(ModelRequest("Which signal reports the scheduler tick?", "trace", ("synthetic:heartbeat",)))
        self.assertEqual(receipt.stop_reason, "completed")
        self.assertEqual(receipt.result.citations, ("synthetic:heartbeat",))

    def test_purpose_and_capability_gates_before_dispatch(self):
        with patch.object(self.broker.worker, "run", side_effect=AssertionError("unexpected dispatch")) as worker:
            self.assertEqual(self.router.infer(self.request(purpose="missing"))["status"], "capability_unavailable")
            self.assertEqual(self.router.infer(self.request(model_digest="unknown"))["status"], "model_unavailable")
            self.admitted = False
            self.assertEqual(self.router.infer(self.request())["status"], "purpose_denied")
            self.admitted = True
            self.approved = False
            self.assertEqual(self.router.infer(self.request())["status"], "model_unavailable")
            self.enabled = False
            self.assertEqual(self.router.infer(self.request())["status"], "disabled")
            worker.assert_not_called()

    def test_modalities_and_counters(self):
        for capability, expected, mime in (("vision", "blue square", "image/png"), ("speech", "", "audio/wav"),
                                            ("embedding", [0.2, 0.8], None), ("coding", "fixture", None),
                                            ("reasoning", "fixture", None)):
            media = {"mime": mime, "data": base64.b64encode(b"synthetic fixture bytes").decode()} if mime else None
            result = self.router.infer(self.request(capability, capability=capability, media=media))
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(result["output"], expected)
            self.assertGreater(result["metrics"]["peak_worker_rss_bytes"], 0)
        self.assertEqual(self.router.infer(self.request(capability="vision"))["status"], "invalid_input")

    def test_audio_embedding_and_paired_rerank_are_fixed_shape_routes(self):
        media = {"mime": "audio/wav", "data": base64.b64encode(b"fixture bytes").decode()}
        audio = self.request("audio", capability="audio_embedding", media=media)
        pair = '{"query":"geometric visuals","document":"A geometric loop"}'
        rerank = self.request(pair, capability="rerank", output_tokens=1)
        self.assertEqual(self.router.infer(audio)["output"], [0.6, 0.8])
        self.assertEqual(self.router.infer(rerank)["output"], 1.25)
        for invalid in ({**audio, "media": None}, {**rerank, "prompt": '{"query":"single"}'},
                        {**rerank, "prompt": '{"query":"x","query":"y","document":"z"}'},
                        {**rerank, "functions": {"review": {}}}):
            self.assertEqual(self.router.infer(invalid)["status"], "invalid_input")
        self.assertEqual(self.router.infer({**rerank, "prompt":
            '{"query":"empty fixture","document":"no match configured"}'})["output"], 0)

    def test_structured_proposal_validation_and_unknown_call(self):
        allowed = {"output": {"confidence": 2}, "calls": [{"name": "review", "arguments": {"topic": "fixture"}}]}
        request = self.request(output_schema={"confidence": "integer"}, functions={"review": {"topic": "string"}})
        response = {"status": "completed", "output": json.dumps(allowed), "metrics": {
            "input_tokens": 24, "output_tokens": 40, "peak_worker_rss_bytes": 2000, "load_ms": 1,
            "first_token_ms": 2, "peak_device_bytes": None, "peak_process_tree_rss_bytes": None}}
        with patch.object(self.broker.worker, "run", return_value=response):
            self.assertEqual(self.router.infer(request)["output"], allowed)
            for invalid in ("not JSON", '{"output": {}, "calls": [], "calls": []}',
                            json.dumps({**allowed, "calls": [{"name": "delete", "arguments": {}}]}),
                            json.dumps({**allowed, "output": {"confidence": True}})):
                response["output"] = invalid
                self.assertEqual(self.router.infer(request)["status"], "invalid_output")

    def test_context_output_oom_and_abnormal_exit(self):
        for prompt, reason in (("x" * 4000, "context_budget"), ("large", "output_budget"),
                               ("oom", "out_of_memory"), ("exit", "worker_failed")):
            with self.subTest(reason=reason):
                result = self.router.infer(self.request(prompt))
                self.assertEqual(result["status"], reason)
                self.assertTrue(result["abstained"])
        self.assertEqual(self.router.infer(self.request())["status"], "completed")

    def test_cancel_kills_worker_and_queue_saturation_is_bounded(self):
        entered, disconnected, cancel = Event(), Event(), Event()
        real_run = self.broker.worker.run

        def observe(*args):
            entered.set()
            try:
                return real_run(*args)
            finally:
                disconnected.set()

        results = []
        with patch.object(self.broker.worker, "run", side_effect=observe):
            first = Thread(target=lambda: results.append(self.router.infer(self.request("delay"), cancelled=cancel.is_set)))
            first.start()
            self.assertTrue(entered.wait(1))
            self.assertEqual(self.router.infer(self.request())["status"], "queue_saturated")
            cancel.set()
            first.join(1)
            self.assertTrue(disconnected.wait(0.7))
            self.assertEqual(results[0]["status"], "cancelled")
        self.assertEqual(self.router.infer(self.request())["status"], "completed")
        self.assertEqual(self.metrics.snapshot()["outcomes"], {"cancelled": 1, "queue_saturated": 1, "completed": 1})

    def test_metrics_keep_worker_counters_private_and_omit_payloads(self):
        result = self.router.infer(self.request("sensitive-fixture-text"))
        self.assertEqual(result["status"], "completed")
        self.assertNotIn("worker_cpu_ms", result["metrics"])
        telemetry = self.metrics.snapshot()
        self.assertEqual(telemetry["outcomes"], {"completed": 1})
        self.assertGreater(telemetry["metrics"]["worker_cpu_ms"]["max"], 0)
        self.assertNotIn("sensitive-fixture-text", json.dumps(telemetry))

    def test_schedule_budget_checks_before_worker_launch(self):
        from decimal import Decimal

        pool = Resources(1000, 256 * 1024**2, 0)
        self.broker.scheduler = WorkloadScheduler(pool, {"text": Workload(pool, 256, Decimal("0.10"), "USD")},
                                                   slots=1, budget="0.10", currency="USD")
        self.assertEqual(self.router.infer(self.request())["status"], "completed")
        with patch.object(self.broker.worker, "run", side_effect=AssertionError("budget cutoff failed")) as worker:
            self.assertEqual(self.router.infer(self.request())["status"], "model_unavailable")
            worker.assert_not_called()
        schedule = self.broker.scheduler.snapshot()
        self.assertEqual(schedule["admissions"], {"admitted":1,"budget_exhausted":1})
        self.assertEqual(schedule["reserved_cost"], "0.10")

    def test_owner_withdrawal_stops_an_active_worker(self):
        entered = Event()
        original = self.broker.worker.run
        results = []

        def observe(*args):
            entered.set()
            return original(*args)

        with patch.object(self.broker.worker, "run", side_effect=observe):
            thread = Thread(target=lambda: results.append(self.router.infer(self.request("delay"))))
            thread.start()
            self.assertTrue(entered.wait(1))
            self.approved = False
            thread.join(0.7)
            self.assertFalse(thread.is_alive())
        self.assertEqual(results[0]["status"], "model_unavailable")
        self.approved = True
        self.assertEqual(self.router.infer(self.request())["status"], "completed")

    def test_native_gpu_budget_rejects_fields_the_runtime_cannot_apply(self):
        raw = {**self.raw, "engine": "llama.cpp", "target":"nvidia", "model_path": "model.gguf",
               "packages":{"llama-cpp-python":"0.3.8"}, "capabilities":["text"],
               "files":[self.raw["files"][1], {**self.raw["files"][0], "path":"model.gguf", "role":"weights"}],
               "limits":{**self.raw["limits"], "gpu_device":0, "gpu_layers":8}}
        self.assertEqual(Manifest.parse(raw).limits.gpu_layers, 8)
        with self.assertRaisesRegex(ValueError, "offload layer budget"):
            Manifest.parse({**raw, "limits":{**raw["limits"], "gpu_fraction_percent":60}})

    def test_deadline_and_content_free_responses(self):
        start = monotonic()
        reply = self.router.infer(self.request("delay", timeout_ms=150))
        self.assertEqual(reply, {"schema_version": "2", "status": "timeout", "abstained": True})
        self.assertLess(monotonic() - start, 0.8)
        sleep(0.08)
        self.assertEqual(self.router.infer(self.request())["status"], "completed")

    def test_approval_and_bundle_drift(self):
        with self.assertRaises(PermissionError):
            Bundle(self.bundle.root, self.manifest, "sha256:" + "0" * 64)
        (self.bundle.root / "extra.json").write_text("{}")
        self.assertEqual(self.router.infer(self.request())["status"], "model_unavailable")
        with self.assertRaises(ValueError):
            Bundle(self.bundle.root, self.manifest, self.manifest.digest)

    def test_manifest_validation(self):
        for invalid in ({**self.raw, "schema_version": "2"}, {**self.raw, "engine": "hosted"},
                        {**self.raw, "files": [{**self.raw["files"][0], "path": "../weights"}]},
                        {**self.raw, "target": "nvidia"}, {**self.raw, "packages": {"torch": "*"}}):
            with self.assertRaises(ValueError):
                Manifest.parse(invalid)

    def test_malformed_frame_and_stale_socket(self):
        with socket.socket(socket.AF_UNIX) as conn:
            conn.connect(str(self.socket))
            conn.sendall(b"\xff\xff\xff\xff")
        with self.assertRaises(OSError):
            Broker(self.socket, self.bundle, enabled=lambda: True, approved=lambda _: True)
        sleep(0.05)
        self.assertEqual(self.router.infer(self.request())["status"], "completed")
