# Local model portfolio

Run the public smoke comparison from the repository root with Python 3.12.

```sh
PYTHONPATH=src python evals/portfolio/benchmark.py --samples 5 --output /tmp/vjstv-smoke.json fixture
```

The two deterministic baselines run through the Unix broker at 4,096 and 16,384
context limits. Their byte counts characterize the fixture tokenizer. The public
suite checks coding and typed tool proposals, reasoning about playback, identity
disambiguation, multilingual visual answers, red and blue frame samples, silence,
text and audio vector ranking, and pairwise reranking. It also exercises malformed
output and a simulated worker memory failure. One frame or one short audio clip
is admitted per request. The synthetic audio stimuli are silence and short test
pulses.

The [versioned v2 report](report.v2.schema.json) contains aggregate latency,
outcome counts, the frozen case digest, artifact digest and weight bytes, runtime
configuration and anonymous host measurements. Prompts, media, model replies and
vectors stay out of reports. Cold-start wall time includes local IPC, worker
startup and artifact loading. OS page cache may be warm. First-token timing is
worker-relative where supported. Decode rate is separate from end-to-end output
tokens per second. Peak worker and process-tree RSS can differ. Device peaks
are available only when the runtime measures them. No energy counter is
collected. Collect isolated energy measurements and any utility-rate assumptions
separately, using the existing [capacity and cost methodology](../../docs/performance/capacity-and-cost.md).

## Run an authorized candidate

Use the [local inference setup](../../docs/architecture/local-inference.md) to
start the owner-approved native bundle on its private socket with the
`portfolio_eval` purpose. Pin the runtime and package variants, model and
tokenizer revision, license review, conversion and quantization in the bundle
manifest. Check package and hardware preflight with `vjstv.inference inspect`
and `vjstv.inference health` via `python -m`. Keep private manifests, approvals,
assets and reports outside Git.

```sh
PYTHONPATH=src python evals/portfolio/benchmark.py --samples 5 --output /tmp/vjstv-native.json approved \
  --manifest /absolute/private/model.json --socket /absolute/private/inference.sock \
  --cases /absolute/private/frozen-cases.json --holdout-digest "$REVIEWED_CASE_DIGEST"
```

The manifest and socket must have matching digests. A missing broker, wrong
digest or failed preflight produces an explicit unexecuted report. A successful
synthetic or native smoke run carries no release approval.

Use [cases.v2.json](cases.v2.json) as a format example. Keep independently written
holdouts out of training and retrieval. The operator pins the exact file bytes,
approves the synthetic or public stimuli, and sets each case's explicit output
budget. The evaluator sends only the prompt, allowed output shape, function
proposal names and optional media. An operator case can use inline base64
for a reviewed image or speech sample within the existing wire and suite limits.
A private holdout file can contain reviewed public input with hidden judgments.
Use independently scripted multilingual speech and annotated visual fixtures for
qualification, including a nonempty transcript and representative scene samples.
The smoke suite's silent clip and solid colors establish only basic contract
behavior.

Run candidates at 4k and 16k context where supported, keeping the holdout,
repeat count, case output and frame budgets fixed. Prepare short and long inputs
within the same suite and examine achieved input lengths before interpreting
context measurements. Run one candidate at a time on the same host when comparing
latency, memory or energy.

```sh
PYTHONPATH=src python evals/portfolio/compare.py --minimum-cases 3 --pass-percent 100 \
  --max-wall-ms 5000 /tmp/vjstv-native-a.json /tmp/vjstv-native-b.json
```

The comparison groups native results by target, context ceiling and timeout.
It excludes unexecuted cases and fixture reports from selection. A candidate
must cover the role's cases, complete every measured request and meet the
requested quality and latency thresholds. Embeddings and reranking must also
pass ranking comparisons. Supply RAM and device limits where required. Within a
group, the smallest eligible pinned weight inventory becomes a shortlist entry
for independent review. The release gate still requires its own receipts,
privacy and security checks, and rollback qualification.

## Small candidates to test first

All [registered native candidates](candidates.v1.json) are unqualified. The
shortlist below is a test order based on model family and adapter compatibility.
Exact artifact revisions, licenses and performance require owner review.

| Role | Small candidate to measure first | Next comparison |
| --- | --- | --- |
| General text and typed proposals | Qwen2.5-1.5B-Instruct with approved GGUF or compatible local safetensors | Escalate only if the held-out text or tool checks fail |
| Coding | Qwen2.5-Coder-1.5B-Instruct | Qwen3-Coder-30B-A3B-Instruct |
| Reasoning | Qwen3-4B-Thinking | DeepSeek-R1-Distill-Qwen-14B |
| Single-image vision and OCR | Qwen3-VL-2B-Instruct on NVIDIA | Qwen3-VL-8B-Instruct |
| Speech recognition | Whisper small on NVIDIA | Whisper large-v3 turbo. Parakeet TDT requires a transducer adapter |
| Text embeddings | Qwen3-Embedding-0.6B with approved GGUF or PyTorch on NVIDIA | Compare compatible encoders on retrieval holdouts |
| Audio embeddings | CLAP HTSAT unfused on NVIDIA | Compare compatible bundles on timed-audio ranking |
| Pairwise reranking | BGE reranker base on NVIDIA | Qwen3 generative reranking needs a yes/no scoring adapter |

Issue [#12](https://github.com/VJsTV/model/issues/12) has a working offline
gateway, broker and conservative refusals. Issue [#13](https://github.com/VJsTV/model/issues/13)
can now be replayed from the workstation. Native measurements, independently
frozen corpora and per-artifact license decisions remain open. The
[#15](https://github.com/VJsTV/model/issues/15) and
[#43](https://github.com/VJsTV/model/issues/43) approval gates stay independent.
Audio and vision coverage here supplements the timed-media evaluation work
under [#28](https://github.com/VJsTV/model/issues/28),
[#29](https://github.com/VJsTV/model/issues/29),
[#30](https://github.com/VJsTV/model/issues/30) and
[#31](https://github.com/VJsTV/model/issues/31).

## Current acceptance status

| Issues | Exercised here | Outstanding evidence |
| --- | --- | --- |
| #2, #12 | Clean locked Python install, cited offline demo, local socket controls, cancellation, timeout, resource and output failure cases | Native driver and package combinations require workstation runs |
| #13 | Reproducible per-role smoke cases and held-out candidate comparison | Owner-reviewed weights, independent quality measurements and hardware comparisons |
| #15, #43 | Existing independent evaluation and promotion controls, plus a content-free native report | Independent sign-off and rollback rehearsal on any selected neural candidate |
| #16 | Worker memory and timing, context and token counters, separate capacity and cost tooling | Measured target-hardware energy and capacity under concurrent native workloads |
| #28–#31 | Short speech and vision input contracts and audio, text and pairwise retrieval fixtures | Multilingual speech accuracy, annotated real-world visual benchmarks, cross-modal embedding evaluation and time-coded retrieval qualification |
