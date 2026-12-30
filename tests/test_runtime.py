import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from vjstv.contracts import ContractError, EvidenceRef, ModelRequest, Visibility
from vjstv.index import EvidenceIndex
from vjstv.runtime import RuntimeConfig, build_local_gateway, capabilities, inspect_runtime, load_config

FAKE_DIGEST = "sha256:" + "1" * 64


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.config_path = Path(scratch.name) / "runtime.toml"
        self.socket_path = self.config_path.with_name("broker.sock")

    def config(self, profile):
        return (
            f'schema_version = "1"\nprofile = "{profile}"\n'
            f'[broker]\nsocket_path = "{self.socket_path.as_posix()}"\n'
            f'model_digest = "{FAKE_DIGEST}"\nmax_output_tokens = 42\n'
        )

    def load(self, contents):
        self.config_path.write_text(contents, encoding="utf-8")
        return load_config(self.config_path)

    def test_registered_configurations(self):
        self.assertEqual(inspect_runtime(RuntimeConfig())["status"], "fixture_available")
        self.assertEqual({profile.target for profile in capabilities()},
                         {"cpu", "apple_silicon", "nvidia"})
        for profile in capabilities():
            with self.subTest(profile=profile.profile_id):
                self.assertEqual(profile.purposes, ("engineering_answer",))
                if profile.transport == "unix":
                    config = self.load(self.config(profile.profile_id))
                    self.assertEqual(config.profile, profile)
                    self.assertEqual(config.policy.max_output_tokens, 42)

    def test_invalid_profiles_and_settings(self):
        valid = self.config("llama-cpp-cpu")
        for contents in (
            self.config("hosted"),
            self.config("fixture-cpu"),
            valid.replace('schema_version = "1"', 'schema_version = "2"'),
            valid.replace(FAKE_DIGEST, "unqualified"),
            valid.replace(str(self.socket_path), "https://broker.invalid"),
            valid.replace("max_output_tokens = 42", "max_output_tokens = true"),
            valid + 'remote_fallback = "https://broker.invalid"\n',
            valid + ("#" * 16_384),
        ):
            with self.subTest(contents=contents[:120]), self.assertRaises(ContractError):
                self.load(contents)

    def test_hardware_preflight(self):
        apple = self.load(self.config("mlx"))
        with patch("vjstv.runtime.platform.system", return_value="Darwin"):
            with patch("vjstv.runtime.platform.machine", return_value="x86_64"):
                self.assertEqual(inspect_runtime(apple)["status"], "host_unsupported")
            with patch("vjstv.runtime.platform.machine", return_value="arm64"):
                self.assertEqual(inspect_runtime(apple)["status"], "broker_socket_unavailable")

        nvidia = self.load(self.config("vllm"))
        with patch("vjstv.runtime.platform.system", return_value="Linux"):
            with patch("vjstv.runtime.Path.is_char_device", return_value=False):
                self.assertEqual(inspect_runtime(nvidia)["status"], "host_unsupported")
            with patch("vjstv.runtime.Path.is_char_device", return_value=True):
                with patch("vjstv.runtime.Path.is_socket", return_value=True):
                    self.assertEqual(inspect_runtime(nvidia), {
                        "profile": "vllm", "status": "broker_socket_present", "inference_tested": False
                    })

    def test_configured_gateway_preserves_admission_and_broker_protocol(self):
        config = self.load(self.config("llama-cpp-cpu"))
        index = EvidenceIndex()
        self.addCleanup(index.close)
        ref = EvidenceRef("e1", "r1", "local", Visibility.PUBLIC, True)
        index.upsert(ref, "A playable frame was observed.")
        request = ModelRequest("Is playback observed?", "trace-1", ("e1",))
        response = {
            "model_digest": FAKE_DIGEST,
            "claims": [{"id": "e1", "revision": "r1", "quote": "A playable frame was observed."}],
        }
        with patch("vjstv.runtime._host_supports", return_value=True):
            with patch("vjstv.runtime.UnixTransport.exchange", return_value=json.dumps(response).encode()) as exchange:
                disabled = build_local_gateway(index, config, allowed=lambda *_: True, enabled=lambda: False)
                self.assertEqual(disabled.answer(request).stop_reason, "disabled")
                denied = build_local_gateway(index, config, allowed=lambda *_: False, enabled=lambda: True)
                self.assertEqual(denied.answer(request).stop_reason, "evidence_denied")
                exchange.assert_not_called()
                gateway = build_local_gateway(index, config, allowed=lambda *_: True, enabled=lambda: True)
                receipt = gateway.answer(request)
                self.assertEqual(receipt.stop_reason, "completed")
                self.assertEqual(receipt.result.trace_id, request.trace_id)
                self.assertEqual(receipt.result.citations, ("e1",))
                payload = json.loads(exchange.call_args.args[0])
                self.assertEqual(payload["max_output_tokens"], 42)
                self.assertEqual(payload["model_digest"], FAKE_DIGEST)
