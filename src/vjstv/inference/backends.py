"""Optional native adapters. All paths refer to an already verified local bundle."""
from __future__ import annotations

from io import BytesIO
from time import monotonic
import wave

from .wire import media_bytes
from .worker import BackendStop, budget

_MIB = 1024**2
_MAX_PIXELS = 1024 * 1024


def _image(media):
    from PIL import Image

    with Image.open(BytesIO(media_bytes(media)), formats=["PNG", "JPEG"]) as image:
        mime = {"PNG": "image/png", "JPEG": "image/jpeg"}[image.format]
        if (mime != media["mime"] or image.width * image.height > _MAX_PIXELS
                or getattr(image, "n_frames", 1) != 1):
            raise BackendStop("invalid_input")
        image.load()
        return image.convert("RGB")


def _waveform(media):
    import numpy as np

    try:
        with wave.open(BytesIO(media_bytes(media)), "rb") as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getcomptype()) != (1, 2, 16000, "NONE"):
                raise BackendStop("invalid_input")
            frames = audio.getnframes()
            if not 1 <= frames <= 96000:
                raise BackendStop("invalid_input")
            contents = audio.readframes(frames)
    except (EOFError, wave.Error) as exc:
        raise BackendStop("invalid_input") from exc
    if len(contents) != frames * 2:
        raise BackendStop("invalid_input")
    return np.frombuffer(contents, dtype="<i2").astype(np.float32) / 32768


def llama_cpp(path, manifest, job, start):
    from llama_cpp import Llama

    limits = manifest.limits
    engine = Llama(model_path=str(path), n_ctx=limits.context_tokens,
                   n_threads=limits.cpu_threads, n_threads_batch=limits.cpu_threads,
                   n_batch=min(128, limits.context_tokens), n_gpu_layers=limits.gpu_layers,
                   verbose=False)
    loaded = monotonic()
    prompt = engine.tokenize(job["prompt"].encode(), add_bos=True, special=False)
    budget(len(prompt), job, manifest)
    tokens = []
    first = None
    stream = engine.generate(prompt, temp=0.0, reset=True)
    for _ in range(job["output_tokens"]):
        token = next(stream, engine.token_eos())
        if token == engine.token_eos():
            break
        if first is None:
            first = monotonic() - start
        tokens.append(token)
    answer = engine.detokenize(tokens, prev_tokens=prompt).decode("utf-8", errors="strict")
    return answer, len(prompt), len(tokens), loaded - start, first, None


def mlx(path, manifest, job, start):
    import mlx.core as mx
    from mlx_lm import load, stream_generate
    from mlx_lm.sample_utils import make_sampler

    memory = manifest.limits.gpu_memory_mib * _MIB
    mx.set_memory_limit(memory)
    mx.set_cache_limit(memory // 4)
    model, tokenizer = load(str(path), tokenizer_config={"trust_remote_code": False})
    loaded = monotonic()
    prompt = tokenizer.encode(job["prompt"])
    budget(len(prompt), job, manifest)
    parts = []
    generated = 0
    first = None
    for item in stream_generate(model, tokenizer, prompt=prompt, max_tokens=job["output_tokens"],
                                sampler=make_sampler(temp=0.0)):
        if first is None:
            first = monotonic() - start
        parts.append(item.text)
        generated = item.generation_tokens
    return "".join(parts), len(prompt), generated, loaded - start, first, int(mx.get_peak_memory())


def vllm(path, manifest, job, start):
    from vllm import LLM, SamplingParams
    from transformers import AutoProcessor

    limits = manifest.limits
    options = {"limit_mm_per_prompt": {"image": 1}} if "vision" in manifest.capabilities else {}
    engine = LLM(model=str(path), tokenizer=str(path), trust_remote_code=False, load_format="safetensors",
                 max_model_len=limits.context_tokens, tensor_parallel_size=1, max_num_seqs=1,
                 gpu_memory_utilization=limits.gpu_fraction_percent / 100, enforce_eager=True, **options)
    loaded = monotonic()
    tokenizer = engine.get_tokenizer()
    prompt_text = job["prompt"]
    inputs = {}
    if job["capability"] == "vision":
        image = _image(job["media"])
        processor = AutoProcessor.from_pretrained(str(path), local_files_only=True, trust_remote_code=False)
        prompt_text = processor.apply_chat_template(_vision_messages(prompt_text, image), tokenize=False,
                                                    add_generation_prompt=True)
        inputs["multi_modal_data"] = {"image": image}
        # Measure expanded image placeholder tokens with the pinned processor before engine dispatch.
        expanded = processor(text=prompt_text, images=[image], return_tensors="pt")
        budget(int(expanded["input_ids"].shape[-1]), job, manifest)
    prompt = tokenizer.encode(prompt_text, add_special_tokens=job["capability"] != "vision")
    budget(len(prompt), job, manifest)
    request = {"prompt_token_ids": prompt, **inputs}
    result, = engine.generate([request], SamplingParams(temperature=0, max_tokens=job["output_tokens"]),
                              use_tqdm=False)
    completion, = result.outputs
    consumed = len(result.prompt_token_ids)
    budget(consumed, job, manifest)
    return completion.text, consumed, len(completion.token_ids), loaded - start, None, None


def _vision_messages(prompt, image):
    return [{"role": "user", "content": [{"type": "image", "image": image}, {"type": "text", "text": prompt}]}]


class _FirstToken:
    def __init__(self, start):
        self.start = start
        self.seen_prompt = False
        self.first = None

    def put(self, _):
        if not self.seen_prompt:
            self.seen_prompt = True
        elif self.first is None:
            self.first = monotonic() - self.start

    def end(self):
        pass


def pytorch(path, manifest, job, start):
    import torch
    from transformers import (AutoModel, AutoModelForCausalLM, AutoModelForImageTextToText,
                              AutoModelForSpeechSeq2Seq, AutoProcessor, AutoTokenizer)

    if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
        raise BackendStop("model_unavailable")
    torch.set_num_threads(manifest.limits.cpu_threads)
    torch.cuda.set_per_process_memory_fraction(manifest.limits.gpu_fraction_percent / 100, 0)
    torch.cuda.reset_peak_memory_stats(0)
    options = {"local_files_only": True, "trust_remote_code": False}
    models = {"vision": AutoModelForImageTextToText, "speech": AutoModelForSpeechSeq2Seq, "embedding": AutoModel}
    role = job["capability"]
    try:
        model = models.get(role, AutoModelForCausalLM).from_pretrained(
            str(path), use_safetensors=True, torch_dtype="auto", **options).to("cuda:0").eval()
        encoder = AutoProcessor if role in {"vision", "speech"} else AutoTokenizer
        processor = encoder.from_pretrained(str(path), **options)
        loaded = monotonic()
        if role == "vision":
            image = _image(job["media"])
            prompt = processor.apply_chat_template(_vision_messages(job["prompt"], image), tokenize=False,
                                                   add_generation_prompt=True)
            inputs = processor(text=prompt, images=[image], return_tensors="pt")
        elif role == "speech":
            audio = _waveform(job["media"])
            inputs = processor(audio, sampling_rate=16000, return_tensors="pt")
        else:
            inputs = processor(job["prompt"], return_tensors="pt", truncation=False)
        input_tokens = int(inputs["input_features" if role == "speech" else "input_ids"].shape[-1])
        budget(input_tokens, job, manifest)
        inputs = {key: value.to(device="cuda:0", dtype=model.dtype) if value.is_floating_point()
                  else value.to("cuda:0") for key, value in inputs.items()}
        first = None
        with torch.inference_mode():
            if role == "embedding":
                hidden = model(**inputs).last_hidden_state[0, -1].float()
                values = torch.nn.functional.normalize(hidden, dim=0).cpu().tolist()
                output = [round(value, 7) for value in values]
                generated = 0
            else:
                probe = _FirstToken(start)
                stream_option = {} if role == "speech" else {"streamer": probe}
                sequence, = model.generate(**inputs, max_new_tokens=job["output_tokens"], do_sample=False,
                                           return_dict_in_generate=False, **stream_option)
                tokens = sequence[1:] if role == "speech" else sequence[input_tokens:]
                output = processor.batch_decode([tokens], skip_special_tokens=True)[0]
                generated = len(tokens)
                first = probe.first
        torch.cuda.synchronize()
        return output, input_tokens, generated, loaded - start, first, torch.cuda.max_memory_reserved(0)
    except torch.cuda.OutOfMemoryError as exc:
        raise BackendStop("out_of_memory") from exc


BACKENDS = {"llama.cpp": llama_cpp, "mlx": mlx, "pytorch": pytorch, "vllm": vllm}
