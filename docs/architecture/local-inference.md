# Local inference boundary

The gateway requires an enabled operator policy and a live evidence admission callback. It accepts a configured
SHA-256 bundle identifier, applies byte and output budgets, admits reviewed public evidence, and has one non-blocking
client slot. It rechecks each quotation and its exact source revision and grant before releasing an answer. Missing
or changed evidence, a denied purpose, an unavailable model and invalid claims cause abstention.

## Operator setup

1. Place an approved artifact bundle in a dedicated, read-only local directory outside Git. Keep the manifest and
   approval file outside the bundle. Include the exact file names, byte lengths and SHA-256 digests of the weights,
   tokenizer, configuration and license text. GGUF embeds the tokenizer. MLX, PyTorch and vLLM load safetensors.
2. Create a [v1 manifest](../../src/vjstv/schemas/v1/inference-manifest.schema.json) with the model revision,
   quantization, exact installed runtime package versions, reviewed license receipt, approved capabilities, purposes
   and resource budgets. Only the owner can attest the artifact and approve its canonical digest for operation.
3. Run `python -m vjstv.inference inspect --manifest private/model.json`. It reports a digest, target, engine,
   capabilities and preflight status. A passing preflight checks installed versions and visible hardware.
4. Save the independently approved digest in `private/approval` and prepare a mode `0700` directory owned by the
   broker user. Run the server as an unprivileged user in the approved local environment.

```sh
python -m vjstv.inference serve --manifest private/model.json --bundle private/model-files \
  --approval private/approval --socket /absolute/private/run/inference.sock --enable
python -m vjstv.inference health --socket /absolute/private/run/inference.sock
```

The broker binds a mode `0600` Unix socket, refuses to replace an existing path, and rechecks the owner approval and
bundle stamps at dispatch and completion. Removing the approved digest or disabling the service blocks dispatch and cancels active inference.
These checks assume the runtime installation and bundle directory are controlled by the local operator. Use an
egress-denied runtime environment and a read-only artifact mount for real models. Install approved native packages
and their locked dependencies out of band. Workers receive a fresh temporary home, offline loading flags and a
minimal environment. Library provisioning, OS isolation and driver restrictions belong to the operator.

| Engine | Target | Adapter path |
| --- | --- | --- |
| Fixture | CPU | Deterministic contract and broker tests |
| llama.cpp | CPU, Apple Silicon, NVIDIA | `llama-cpp-python` with a pinned GGUF and explicit CPU threads and GPU layers |
| MLX | Apple Silicon | `mlx-lm` text generation with a bounded MLX allocator and cache |
| PyTorch | NVIDIA | Transformers safetensors for text, image understanding, compatible encoder-decoder speech models and embeddings |
| vLLM | NVIDIA | One device and one sequence for local text or supported single-image generation |

Text adapters serve text, coding and reasoning when explicitly listed in the manifest. Route `(capability, purpose)`
to one approved bundle and socket with `vjstv.inference.client.Router`. The caller verifies admission on each request.
The broker enforces the manifest purpose, capability and model digest before loading weights. Vision accepts one
local PNG or JPEG up to 192 KiB and one megapixel. Speech accepts short 16 kHz, mono, PCM16 WAV. Media rights and
acquisition remain the caller’s responsibility. Synthetic fixtures exercise the socket routes without model weights.

One disposable worker runs at a time. `--queue` permits zero to eight waiting requests. A server deadline covers
queue wait, worker startup, artifact loading and generation. Timeout, disconnect, cancellation and output overflow
terminate the worker process group. Native adapters check tokenized context and generation ceilings. The worker
limits CPU, threads and CPU address space. The NVIDIA path restricts device visibility, samples process-tree RSS,
and configures the runtime’s memory fraction. MLX configures unified-memory and cache budgets. llama.cpp limits
offload by GPU layer count on Apple and NVIDIA. Use zero for numeric GPU budget fields the selected adapter does
not use.
Process-tree RSS sampling can miss brief peaks and sums shared pages. Use host-level limits where a hard GPU or
system-memory boundary is needed. Cold load per request is intentional for the cancellation boundary.

## Socket protocols

Frames have a four-byte network-order unsigned length followed by UTF-8 JSON. Version 1 accepts `schema_version`,
`model_digest`, `task`, `purpose`, `max_output_tokens` and `evidence` entries with `id`, `revision` and `text`. It
returns `model_digest` and exact `claims` with `id`, `revision` and `quote`. Broker and gateway independently reject
unsupported or fabricated citations.

The [v2 wire schema](inference-wire.v2.schema.json) defines health requests, typed inference drafts, metrics and
content-free stop reasons. `Router` adds `abstained` to its Python result. The request takes a trace ID, digest,
public classification, purpose, prompt, capability, media, token limit, timeout, optional output schema and a function
proposal allowlist. Structured objects require an exact set of typed fields. Function names and arguments are
validated at the broker and client. Calls are proposals for human review and stay inert. Evidence-backed claims must
use the existing gateway and its source checks. Keep prompts, media and model output out of telemetry.

Health exposes preflight status. A successful response reports worker RSS, token counts, load and first-token timing
when the runtime observes it, and device or process-tree metrics when available. Preflight offers no qualification
receipt. Run `make check`, `make check-schemas` and `make demo` for the offline repository checks.

## Existing runtime configuration

`vjstv runtime list` shows the profile IDs and their approved purpose. `fixture-cpu` runs `vjstv demo` in-process.
The profiles `llama-cpp-cpu`, `llama-cpp-metal`, `llama-cpp-cuda`, `mlx`, `pytorch` and `vllm` use the broker.

```toml
schema_version = "1"
profile = "llama-cpp-cpu"

[broker]
socket_path = "/absolute/private/run/inference.sock"
model_digest = "sha256:0000000000000000000000000000000000000000000000000000000000000000"
timeout_seconds = 5
max_input_bytes = 32000
max_output_tokens = 256
```

Replace the example digest with the owner's approved bundle digest. `vjstv runtime check --config private/runtime.toml`
checks host compatibility and socket presence. `build_local_gateway` takes an explicit evidence admission function
and kill switch. The default routing policy requires `engineering_answer`. Use version 2 for reviewed portfolio
measurements and explicit typed capabilities.

The extractive gateway rechecks the full evidence bundle immediately before
dispatch, while waiting on its Unix transport and before releasing the
answer. A revoked or replaced source stops the local request and clears
the citation set. Test transports with a synchronous exchange still receive
the same pre-dispatch and response-release checks. The gateway admits
reviewed public evidence only.
