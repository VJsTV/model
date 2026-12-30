# Local model portfolio

Run the public fixture comparison from the repository root with Python 3.12.

```sh
PYTHONPATH=src python evals/portfolio/benchmark.py --samples 5 --output /tmp/vjstv-portfolio.json fixture
```

The harness launches disposable workers through the same Unix broker used by the local adapters. It measures two
deterministic fixtures at 4,096 and 16,384 context limits. The fixtures use a UTF-8 byte tokenizer and bounded
padding, so their token counts and timing characterize the broker rehearsal. The native adapters count tokens
with the bundled tokenizer. The report keeps case IDs, counters, artifact digests and metrics. The oracle operates
on answers inside the process. Reports carry no prompts, media, generated text or embedding vectors.

## Measured fixture rehearsal

Linux x86-64, Python 3.12.14, one CPU thread per worker, five samples per case. The 12 cases cover coding review,
reasoning grounded in an observation, duplicate names, multilingual captions, two sampled flicker colors, silence,
embedding ranking, malformed structured output and simulated memory failure. Ranking compares the cosine score of
the correct duplicate-name match with a different person. The weak fixture deliberately misses coding schema,
multilingual caption and ranking checks. Each image case has a fixed budget of one generated frame.

| Fixture | Context limit | Expected outcomes | Retrieval pairs ranked correctly | Wall p50 | Wall p95 | End-to-end fixture tokens / s | Peak worker RSS |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Exact | 4,096 | 60/60 | 5/5 | 85.19 ms | 111.63 ms | 176.19 | 18.3 MiB |
| Weak | 4,096 | 50/60 | 0/5 | 83.32 ms | 101.05 ms | 70.93 | 18.6 MiB |
| Exact | 16,384 | 60/60 | 5/5 | 87.07 ms | 108.41 ms | 182.12 | 18.7 MiB |
| Weak | 16,384 | 50/60 | 0/5 | 84.95 ms | 119.54 ms | 70.13 | 18.8 MiB |

Fixture load p50 ranged from 0.27 to 0.30 ms. Worker time to first emitted fixture token p50 ranged from 0.28 to
0.33 ms. End-to-end throughput divides generated fixture tokens by wall time across completed calls, including
startup and IPC. RSS reports the worker peak. NVIDIA process-tree RSS and runtime-device peak fields are optional
and remain empty for this CPU run. Every run includes the artifact and case digests, achieved input tokens, stop
reasons and per-case timing in the [versioned report](report.v1.schema.json).

## Native candidates and compatibility

The [candidate register](candidates.v1.json) records upstream card links and the intended integration path. Every
native candidate is unqualified. The cloud rehearsal had Linux CPU only, no reviewed weights, and no Apple Silicon
or NVIDIA device. The native adapter tests exercise deterministic API doubles. Licensing, model quality, VRAM and
runtime support for specific releases require a separate native run.

| Role | Comparison | Current compatibility decision |
| --- | --- | --- |
| Coding | Qwen3-Coder-30B-A3B and the smaller Qwen2.5-Coder-1.5B | Evaluate approved GGUF on llama.cpp and approved local safetensors on MLX or NVIDIA vLLM |
| Reasoning | DeepSeek-R1-Distill-Qwen-14B and Qwen3-4B-Thinking | Compare constrained diagnosis and schema reliability at both context limits |
| Vision and OCR | Qwen3-VL-8B and Qwen3-VL-2B | PyTorch and vLLM have a single-image path for compatible bundles. Apple vision compatibility needs a separate adapter and run |
| Speech | Whisper large-v3 turbo and Parakeet TDT 0.6B | PyTorch supports compatible encoder-decoder speech models. Parakeet needs a transducer adapter |
| Retrieval | Qwen3 text embedding, Qwen3-VL embedding, CLAP and Qwen3 reranking | The text embedding path is implemented. Multimodal embedding, audio embedding and reranking candidates need their own adapters |

Use the smallest candidate that meets the independently reviewed quality, budget and security thresholds. Leave each
unqualified role disabled. Roll back by removing its approval or restoring the previously qualified digest and
reapplying current grants. This portfolio intentionally publishes no native winner.

## Authorized native comparison

Use the [local inference setup](../../docs/architecture/local-inference.md) to start an approved bundle with
`portfolio_eval` in its manifest. Pin the card revision, runtime package versions, artifact conversion and tokenizer,
quantization, license review and file digests before each run. Keep artifacts and private receipts outside Git.

```sh
PYTHONPATH=src python evals/portfolio/benchmark.py --samples 5 --output /tmp/vjstv-native.json approved \
  --manifest private/model.json --socket /absolute/private/run/inference.sock
```

Run each supported candidate at both approved context limits using manifests and cases reviewed for its exact
local tokenizer. `--cases` accepts a versioned set of operator-approved synthetic cases. The shipped cases are
short. To compare loaded contexts, size the supplied prompts for each tokenizer and verify achieved counts in the
report. Keep the case intent, output ceilings, oracle and frame budget fixed across comparators. A native run is
recorded as an unqualified measurement pending independent review under #15 and release gating under #43. Keep
compatibility gaps, memory failures and missing registrations visible in the report. [Portfolio issue #13](https://github.com/VJsTV/model/issues/13)
