import sys
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from vjstv.inference.backends import llama_cpp, mlx, pytorch, vllm
from vjstv.inference.worker import BackendStop


class AdapterContractTests(unittest.TestCase):
    def setUp(self):
        self.path = Path("/private/fixture-bundle/model")
        self.model = SimpleNamespace(limits=SimpleNamespace(context_tokens=128, cpu_threads=2,
            gpu_layers=0, gpu_memory_mib=512, gpu_fraction_percent=60), capabilities=("text",))
        self.job = {"capability": "text", "prompt": "a local prompt", "output_tokens": 3, "media": None}

    def test_llama_local_file_context_and_exact_generated_tokens(self):
        native = Mock()
        native.tokenize.return_value = [1, 2]
        native.generate.return_value = iter([8, 9, 0])
        native.token_eos.return_value = 0
        native.detokenize.return_value = b"local"
        factory = Mock(return_value=native)
        with patch.dict(sys.modules, {"llama_cpp": SimpleNamespace(Llama=factory)}):
            result = llama_cpp(self.path, self.model, self.job, monotonic())
            self.assertEqual(result[:3], ("local", 2, 2))
            native.tokenize.return_value = [1] * 126
            with self.assertRaisesRegex(BackendStop, "context_budget"):
                llama_cpp(self.path, self.model, self.job, monotonic())
        self.assertEqual(factory.call_args.kwargs["model_path"], str(self.path))
        self.assertEqual(factory.call_args.kwargs["n_threads"], 2)
        native.generate.assert_called_once()

    def test_mlx_uses_private_path_memory_and_stream_counters(self):
        engine = Mock()
        engine.get_peak_memory.return_value = 4096
        loader = Mock(return_value=(object(), SimpleNamespace(encode=lambda _: [1, 2, 3])))
        stream = Mock(return_value=iter([SimpleNamespace(text="a", generation_tokens=1),
                                        SimpleNamespace(text="b", generation_tokens=2)]))
        modules = {"mlx": SimpleNamespace(core=engine), "mlx.core": engine,
                   "mlx_lm": SimpleNamespace(load=loader, stream_generate=stream),
                   "mlx_lm.sample_utils": SimpleNamespace(make_sampler=lambda **_: object())}
        with patch.dict(sys.modules, modules):
            result = mlx(self.path, self.model, self.job, monotonic())
        self.assertEqual(result[:3], ("ab", 3, 2))
        self.assertEqual(result[-1], 4096)
        loader.assert_called_once_with(str(self.path), tokenizer_config={"trust_remote_code": False})
        engine.set_memory_limit.assert_called_once_with(512 * 1024**2)
        self.assertEqual(stream.call_args.kwargs["max_tokens"], 3)

    def test_vllm_uses_one_device_sequence_and_local_safetensors(self):
        native = Mock()
        native.get_tokenizer.return_value.encode.return_value = [8, 1]
        native.generate.return_value = [SimpleNamespace(prompt_token_ids=[8, 1], outputs=[
            SimpleNamespace(text="local", token_ids=[5])])]
        factory = Mock(return_value=native)
        with patch.dict(sys.modules, {"vllm": SimpleNamespace(LLM=factory, SamplingParams=dict),
                                      "transformers": SimpleNamespace(AutoProcessor=Mock())}):
            result = vllm(self.path, self.model, self.job, monotonic())
        args = factory.call_args.kwargs
        self.assertEqual((args["model"], args["load_format"], args["tensor_parallel_size"], args["max_num_seqs"]),
                         (str(self.path), "safetensors", 1, 1))
        self.assertEqual(args["gpu_memory_utilization"], 0.6)
        self.assertFalse(args["trust_remote_code"])
        self.assertEqual(result[:3], ("local", 2, 1))
        self.assertIsNone(result[4])

    def test_pytorch_rejects_missing_cuda_before_weights_load(self):
        torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
        modules = SimpleNamespace(**{name: Mock() for name in (
            "AutoModel", "AutoModelForCausalLM", "AutoModelForImageTextToText", "AutoModelForSpeechSeq2Seq",
            "AutoTokenizer", "AutoProcessor")})
        with patch.dict(sys.modules, {"torch": torch, "transformers": modules}):
            with self.assertRaisesRegex(BackendStop, "model_unavailable"):
                pytorch(self.path, self.model, self.job, monotonic())
        modules.AutoModelForCausalLM.from_pretrained.assert_not_called()
