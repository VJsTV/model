# Local neural adapter contracts

The inference broker accepts two additional capabilities on the existing v2 wire.
Both require an owner-approved manifest, the bound purpose and a live admission check.
Use only reviewed public inputs and retain media grants at the caller.

| Manifest capability | Engine | Input | Result |
| --- | --- | --- | --- |
| `audio_embedding` | PyTorch on NVIDIA | 48 kHz mono PCM16 WAV, at most 96,000 samples and 192 KiB including the WAV header | A normalized CLAP projection vector |
| `rerank` | PyTorch on NVIDIA | A JSON string in `prompt` containing exactly `query` and `document` | One finite raw relevance logit |
| `embedding` | PyTorch on NVIDIA | Text in `prompt` | A normalized final-token embedding from the pinned encoder |
| `embedding` | llama.cpp on CPU, Apple Silicon or NVIDIA | Text in `prompt` | A normalized pooled vector from the pinned GGUF encoder |

For reranking, pass one pair per request and set `output_tokens` to 1. Sort scores
from the same manifest and query in descending order. Use the existing retrieval
order or stable source IDs to break ties. Compare only approved candidates from
the same search. Raw logits carry no calibrated probability or admission
decision. The adapter requires a compatible single-logit sequence classification
checkpoint. A generative Qwen3 reranker needs a separate scoring adapter.

CLAP uses the pinned extractor and audio projection. A full checkpoint may
include unused text weights. Missing or incompatible audio projection weights
fail the request. Pin the extractor configuration in the bundle. Audio vectors
are restricted derivatives. Before indexing, bind each vector to its source
revision, timed segment, authorization and exact embedding space. The text
embedding role and CLAP audio projection are separate spaces. Pin text vectors
to the exact backend, artifact and pooling behavior before reuse.

MLX, vLLM and PyTorch text generation use the pinned tokenizer's chat template
when present. The context check counts the rendered input. llama.cpp applies a
JSON grammar to typed object and function-proposal requests. Both broker and client
still validate decoded output, exact fields and allowed function proposals. Tools
stay inert. Native constructors that reject a local artifact with an I/O or
configuration error yield `model_load_failed`.

The broker currently runs one disposable worker per request. llama.cpp already
batches prompt work within one request, and MLX has an allocator cache ceiling.
Cross-request model residency, prompt or KV reuse and dynamic multi-request
batching require independent cancellation and authorization checks, per-tenant
cache isolation and measured limits. Existing quantized GGUF and compatible
safetensors bundles remain owner-selected and pinned. No automatic conversion
or weight quantization occurs during inference.

Use the optional manifest limit `prefill_tokens` to tune prompt processing
chunks for llama.cpp or MLX within the approved context. Benchmark each new
manifest digest separately. Omitting the limit preserves the previous runtime
defaults. The broker may also expose an in-worker decode rate after the first
token. End-to-end throughput remains a separate wall-clock measure.
For MLX, `kv_cache_bits` optionally enables 4- or 8-bit KV quantization within
the worker for the current request. Leave the field absent for the runtime
default. Qualify quality, throughput and peak memory again whenever the value
changes. Each variant has its own manifest digest.
