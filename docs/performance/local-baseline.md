# Local workload baseline

Run the synthetic suite with Python 3.12. FFmpeg is optional. The media inputs are generated solid images, silence
and test frames. The encoder writes to a null sink. No recording, stream or viewer data enters the suite.

```sh
PYTHONPATH=src python evals/capacity/benchmark.py --samples 5 --output /tmp/vjstv-workload.json
```

The [report schema](../../evals/capacity/benchmark-report.v1.schema.json) identifies the workload digest, interpreter,
platform, visible CPU count, cgroup limits, and optional NVIDIA memory and utilization samples. NVIDIA samples
are point-in-time device counters without names or serials. Native peak device allocation comes from supported model
adapters. Apple Silicon reports unified memory. Missing GPU, device and codec measurements stay unavailable.

For approved native inference on CPU, Apple Silicon or NVIDIA, rerun with the same workload file and add
`--manifest /absolute/model.json --bundle /absolute/model-files --approved-digest sha256:…`. The approved broker
must support `text` and `portfolio_eval`. The report records its actual input and output token counts and the bundle
digest. Compare equal model families, contexts, output budgets, quality and workload digests. Different tokenizers
can tokenize the same request differently. Device RSS accounting and FFmpeg builds can differ by platform.

## Observed synthetic run

Linux x86-64, Python 3.12.14, 5 visible CPUs, 4-core cgroup quota, 32 GiB cgroup RAM limit, FFmpeg 7.1.5,
five samples per workload. The benchmark launched cold workers and counted their completed results. Each media
sample includes the cost of starting FFmpeg. These are measurements of fixtures on this host.

| Workload | Median throughput | Median process CPU per sample | Maximum RSS |
| --- | ---: | ---: | ---: |
| SQLite FTS5 lexical retrieval | 40,105 queries/s | See receipt | Benchmark-process high water in receipt |
| Warm 256-entry retrieval cache | 4,802,959 queries/s | See receipt | Benchmark-process high water in receipt |
| Image generation and resize | 255 frames/s | 9 ms | 31.5 MiB |
| Silence generation and resampling | 66.8 audio-seconds/s | 14 ms | 30.9 MiB |
| Video preprocessing | 854 frames/s | 16 ms | 31.5 MiB |
| H.264 synthetic encoding | 649 frames/s | 42 ms | 35.8 MiB |

The cache uses the same fixed query stream over an immutable in-memory index and checks every result. Its warm
repeated-query speed is a cache-hit bound for the fixture. Shared production retrieval would require a current grant
and revision check, authorization-aware keys, and invalidation on withdrawal before serving any cached evidence.
The benchmark cache stays local to the fixture and is discarded at process exit.

Serial broker cold latency was **77.14 ms p50** and **82.29 ms p95**. The fixture reported 0.24 ms p50 load,
0.25 ms p50 time to its first fixture unit, 74.44 ms p50 worker CPU and 18.5 MiB peak worker RSS. Its output was
90.74 fixture bytes/s p50 end to end. These timing scopes separate process startup from the worker clock. Native
first-token and decode rates remain unavailable here. The three-client burst completed two requests and refused
one at the configured queue limit. One driven cancellation stopped the fixture worker. Queue wait reached 77.0 ms,
and the single handler slot was busy for 98.2% of this intentionally loaded measurement window.

`BrokerMetrics.snapshot()` exposes only bounded counters, occupancy and distributions. One process-local optional
collector observes the existing one-worker broker. The queue is the admitted waiting work behind its worker slot.
Health checks use the same dispatch slot. Percentiles summarize the last 4,096 observations per series. CPU, token
and load metrics returned by the worker cover completed model work. Worker CPU excludes native child workers.
Canceled and timed-out work contributes to service time and the relevant outcome counter. Model decode throughput
uses tokens after the first token divided by the remaining worker wall interval and is absent when unobserved.

GPU-native acceleration, quantization variants, batching and Rust changes remain unmeasured. Use the same
workload and quality gates on each candidate before choosing an optimization. [Capacity issue #16](https://github.com/VJsTV/model/issues/16)
