# Local capacity and operating costs

Use the [scenario](../../evals/capacity/planning-scenario.v1.json) as a synthetic worked example. Its versioned
[input](../../evals/capacity/planning-scenario.v1.schema.json) and [report](../../evals/capacity/planning-report.v1.schema.json)
keep each price, effective date, currency, quantity and unit visible. Prices are illustrative. Missing or future-dated
rates leave costs unknown when the corresponding quantity is nonzero. Mixed currencies are rejected.

```sh
PYTHONPATH=src python evals/capacity/scenario.py --output /tmp/vjstv-capacity-plan.json
```

## Cost scenarios

- **Inference** counts initial and retry attempts, input and output tokens, and measured or explicitly assumed
  seconds per attempt. Local energy uses active and idle watts across the allocated worker-hours. Equipment
  amortization uses a dated purchase price divided by useful life, or a dated monthly hardware allocation.
- **Video analysis** uses frames and a measured or explicitly assumed per-worker processing rate. **Broadcast
  encoding** separately uses channel-hours, extra retry hours, and observed channels per encoder. Rented compute
  uses a dated worker-hour rate. The example uses separate allocations so shared idle and hardware costs are not
  attributed twice. Replace those allocations with the owner’s proportional shares if planning a shared host.
- **Storage and delivery** use decimal GB. The steady-state retention volume is daily ingest times retention days
  times copies. Round aggregate volume up to the billing increment and multiply by period days over a 30-day
  billing month. Delivery is viewer-minutes times effective bitrate, rounded separately. The estimate assumes a
  constant delivered bitrate and excludes protocol overhead unless the input includes it.
- **Web control and operator time** stay in separate lines. The audience output contains only scenario viewer-minutes
  and delivery bytes. It carries no identifiers or measured audience data.

The 120-minute event with 100 complete views produces **12,000 viewer-minutes** and **270 GB** at the assumed
3 Mb/s. Three channels over 30 days produce **2,160 channel-hours** before retries. The synthetic rates give an
inference allocation of $22.90, a video-analysis cost of $2.33, and an encoding allocation of $47.05. Egress and
web-control rates are missing, so the overall total is unknown. A local idle machine can still incur amortization
and standby energy at zero traffic.

## Capacity and admission

`estimate_capacity` caps independent parallel workers by the least of configured slots, CPU reservation, RAM
or dedicated VRAM. It divides the result by the supplied service interval, then applies the target occupancy.
Reserve host, OS and media overhead first. The calculation assumes one resident model per worker. If service time
is absent, throughput and projected occupancy stay unknown. Forecasts are planning estimates. Validate observed
queue waits and latency against the real burst and continuous-service workloads.

`WorkloadScheduler` reserves resources and a worst-case Decimal cost before dispatch. It integrates with the broker's
existing bounded waiting queue through `Broker(..., scheduler=...)`. Configure one shared scheduler for cooperating
brokers in the same process, with workload profiles pinned to actual manifest limits and approved worst-case cost.
Choose measured CPU, RAM and dedicated VRAM footprints with headroom. Account for Apple GPU allocations inside
unified RAM. Use separate pools for unshared devices and coordinate budgets externally across processes or hosts.

A lock makes admission atomic. A denied or unknown cost, exhausted budget, expired deadline, unavailable resource
reservation, or excess output ceiling stops work before launching. The reservation releases CPU, RAM, VRAM and slots
after success, failure or cancellation. The period budget keeps the full reserved upper cost for each admitted attempt.
That policy is intentionally conservative when actual cost is incomplete. The application sees `model_unavailable`
for private resource and budget denials, and API responses never include prices. An operator can read fixed reason
counts and remaining resources from the scheduler snapshot. Usage accounting is in memory within the configured
planning window. Use an owner-persisted spend ceiling across restarts for a durable budget.

## Hardware recommendation

Keep the current CPU environment for repository retrieval, integration testing, and small synthetic preprocess runs.
Its one-slot fixture timing establishes an orchestration baseline. Native inference latency, power draw, quality and
memory are unmeasured. Use owned hardware first for a native trial with approved weights and reviewed evidence.
Keep encoding capacity reserved independently of inference.

| Configuration | Evidence and evaluation path |
| --- | --- |
| Current Linux CPU | Measured synthetic orchestration and media processing. Add CPU llama.cpp with an approved GGUF and repeat the workload to establish useful native request capacity |
| Existing Apple Silicon, mini-class and Studio-class | Machine fit, operating power and native MLX or llama.cpp performance are unknown. Measure unified-memory pressure, model cold load and the same workload on the exact available SKU |
| NVIDIA workstation | CUDA/vLLM or PyTorch throughput, VRAM peaks and sustained power are unknown. Use an approved local bundle and the same corpus and concurrency. Measure the media pipeline separately |
| Rented GPU scenario | Compare owner-reviewed hourly assumptions only after an equivalent measured workload and an explicitly authorized data boundary. The scenario runner makes no provider calls |

Use a comparable bundle, achieved context length, fixed media budgets, measured sustained power, and independent quality
results before deciding on acquisition. Quantization, batch size, native acceleration and Rust need paired measurements
under those conditions. Only the fixture retrieval cache was compared here. [Measured baseline](local-baseline.md)
