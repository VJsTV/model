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
            gpu_layers=0, gpu_memory_mib=512, gpu_fraction_percent=60, prefill_tokens=None, kv_cache_bits=None), capabilities=("text",))
        self.job = {"capability": "text", "prompt": "a local prompt", "output_tokens": 3, "media": None}

    def test_llama_local_file_context_and_exact_generated_tokens(self):
        native = Mock()
        native.tokenize.return_value = [1, 2]
        native.generate.return_value = iter([8, 9, 0])
        native.token_eos.return_value = 0
        native.detokenize.return_value = b"local"
        factory = Mock(return_value=native)
        self.model.limits.prefill_tokens = 32
        with patch.dict(sys.modules, {"llama_cpp": SimpleNamespace(Llama=factory)}):
            result = llama_cpp(self.path, self.model, self.job, monotonic())
            self.assertEqual(result[:3], ("local", 2, 2))
            native.tokenize.return_value = [1] * 126
            with self.assertRaisesRegex(BackendStop, "context_budget"):
                llama_cpp(self.path, self.model, self.job, monotonic())
        self.assertEqual(factory.call_args.kwargs["model_path"], str(self.path))
        self.assertEqual(factory.call_args.kwargs["n_threads"], 2)
        self.assertEqual(factory.call_args.kwargs["n_batch"], 32)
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
        self.model.limits.prefill_tokens = 64
        self.model.limits.kv_cache_bits = 8
        with patch.dict(sys.modules, modules):
            result = mlx(self.path, self.model, self.job, monotonic())
        self.assertEqual(result[:3], ("ab", 3, 2))
        self.assertEqual(result[-1], 4096)
        loader.assert_called_once_with(str(self.path), tokenizer_config={"trust_remote_code": False})
        engine.set_memory_limit.assert_called_once_with(512 * 1024**2)
        self.assertEqual(stream.call_args.kwargs["max_tokens"], 3)
        self.assertEqual(stream.call_args.kwargs["prefill_step_size"], 64)
        self.assertEqual(stream.call_args.kwargs["kv_bits"], 8)
        self.assertEqual(stream.call_args.kwargs["quantized_kv_start"], 0)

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

    def test_llama_uses_schema_grammar_and_hides_failed_model_load(self):
        native = Mock()
        native.tokenize.return_value = [1, 2]
        native.generate.return_value = iter([8, 0])
        native.token_eos.return_value = 0
        native.detokenize.return_value = b"{}"
        grammar = Mock()
        factory = Mock(return_value=native)
        module = SimpleNamespace(Llama=factory, LlamaGrammar=grammar)
        with patch.dict(sys.modules, {"llama_cpp": module}):
            llama_cpp(self.path, self.model, {**self.job, "grammar": {"type": "object"}}, monotonic())
            factory.side_effect = ValueError("/private/weights")
            with self.assertRaisesRegex(BackendStop, "^model_load_failed$"):
                llama_cpp(self.path, self.model, self.job, monotonic())
        grammar.from_json_schema.assert_called_once_with('{"type":"object"}', verbose=False)
        self.assertIs(native.generate.call_args.kwargs["grammar"], grammar.from_json_schema.return_value)

    def test_mlx_counts_exact_chat_template_tokens_before_generation(self):
        engine = Mock()
        tokenizer = Mock(chat_template="a pinned template")
        tokenizer.apply_chat_template.return_value = [1] * 126
        stream = Mock()
        modules = {"mlx": SimpleNamespace(core=engine), "mlx.core": engine,
                   "mlx_lm": SimpleNamespace(load=lambda *args, **kwargs: (object(), tokenizer),
                                             stream_generate=stream),
                   "mlx_lm.sample_utils": SimpleNamespace(make_sampler=Mock())}
        with patch.dict(sys.modules, modules):
            with self.assertRaisesRegex(BackendStop, "context_budget"):
                mlx(self.path, self.model, self.job, monotonic())
        tokenizer.apply_chat_template.assert_called_once_with(
            [{"role": "user", "content": self.job["prompt"]}], tokenize=True, add_generation_prompt=True)
        stream.assert_not_called()

    def test_pytorch_clap_and_reranker_use_pinned_model_weights_and_typed_outputs(self):
        from contextlib import nullcontext

        class CudaOOM(Exception):
            pass

        cuda = Mock()
        cuda.is_available.return_value = True
        cuda.device_count.return_value = 1
        cuda.OutOfMemoryError = CudaOOM
        cuda.max_memory_reserved.return_value = 4096
        torch = SimpleNamespace(cuda=cuda, set_num_threads=Mock(), inference_mode=nullcontext, nn=Mock())
        modules = SimpleNamespace(**{name: Mock() for name in (
            "AutoModel", "AutoModelForCausalLM", "AutoModelForImageTextToText", "AutoModelForSpeechSeq2Seq",
            "AutoTokenizer", "AutoProcessor", "AutoModelForSequenceClassification", "ClapAudioModelWithProjection",
            "ClapFeatureExtractor")})
        tensor = Mock()
        tensor.is_floating_point.return_value = False
        tensor.to.return_value = tensor
        engine = Mock()
        engine.to.return_value.eval.return_value = engine
        for model_type in (modules.ClapAudioModelWithProjection, modules.AutoModelForSequenceClassification):
            model_type.from_pretrained.return_value = (engine, {})
        tokenizer = modules.AutoTokenizer.from_pretrained.return_value
        extractor = modules.ClapFeatureExtractor.from_pretrained.return_value
        doc = {**self.job, "capability": "rerank", "prompt": '{"query":"a","document":"b"}'}
        audio = {**self.job, "capability": "audio_embedding", "media": {"mime": "audio/wav"}}
        with patch.dict(sys.modules, {"torch": torch, "transformers": modules}), patch(
                "vjstv.inference.backends._waveform", return_value="samples") as waveform:
            tensor.shape = (1, 4)
            tokenizer.return_value = {"input_ids": tensor}
            engine.return_value.logits = SimpleNamespace(shape=(1, 1), item=lambda: 2.5)
            self.assertEqual(pytorch(self.path, self.model, doc, monotonic())[:3], (2.5, 4, 0))
            tokenizer.assert_called_once_with("a", "b", return_tensors="pt", truncation=False)
            engine.return_value.logits = SimpleNamespace(shape=(1, 2))
            with self.assertRaisesRegex(BackendStop, "invalid_output"):
                pytorch(self.path, self.model, doc, monotonic())
            tensor.shape = (1, 4, 6, 3)
            extractor.return_value = {"input_features": tensor}
            engine.return_value = SimpleNamespace(audio_embeds=[Mock()])
            torch.nn.functional.normalize.return_value.cpu.return_value.tolist.return_value = [0.6, 0.8]
            self.assertEqual(pytorch(self.path, self.model, audio, monotonic())[:3], ([0.6, 0.8], 6, 0))
            waveform.assert_called_once_with(audio["media"], rate=48000)
            extractor.assert_called_once_with("samples", sampling_rate=48000, padding="pad", return_tensors="pt")
            modules.ClapAudioModelWithProjection.from_pretrained.return_value = (engine, {"missing_keys": ["head"]})
            with self.assertRaisesRegex(BackendStop, "model_load_failed"):
                pytorch(self.path, self.model, audio, monotonic())
            modules.ClapAudioModelWithProjection.from_pretrained.side_effect = CudaOOM()
            with self.assertRaisesRegex(BackendStop, "out_of_memory"):
                pytorch(self.path, self.model, audio, monotonic())
        modules.AutoModelForSequenceClassification.from_pretrained.assert_called_with(
            str(self.path), output_loading_info=True, use_safetensors=True, torch_dtype="auto",
            local_files_only=True, trust_remote_code=False)

    def test_llama_embeddings_enforce_context_before_native_dispatch(self):
        native = Mock()
        native.tokenize.return_value = [1, 2]
        native.embed.return_value = ([0.6, 0.8], 2)
        factory = Mock(return_value=native)
        job = {**self.job, "capability": "embedding"}
        with patch.dict(sys.modules, {"llama_cpp": SimpleNamespace(Llama=factory)}):
            self.assertEqual(llama_cpp(self.path, self.model, job, monotonic())[:3], ([0.6, 0.8], 2, 0))
            native.tokenize.return_value = [1] * 126
            with self.assertRaisesRegex(BackendStop, "context_budget"):
                llama_cpp(self.path, self.model, job, monotonic())
        self.assertTrue(factory.call_args.kwargs["embedding"])
        native.embed.assert_called_once_with(job["prompt"], normalize=True, truncate=False, return_count=True)
        native.generate.assert_not_called()
