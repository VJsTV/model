# Rust evaluation for the offline release gate

The release gate uses Python 3.12 for bounded manifest parsing, policy and SQLite
transactions. Signature verification runs in a separate OpenSSL 3 process with
owner-supplied public keys. The current model needs a low-frequency,
control-plane decision and has no agreed throughput or latency target for the
host supervisor.

A synthetic replay on Linux x86-64, Python 3.12.14 and OpenSSL 3.5.7 measured the
following after a warm-up call. Verification includes starting the verifier
process and preparing temporary inputs.

| Operation | Samples | p50 | p95 |
| --- | ---: | ---: | ---: |
| Parse and canonicalize the v2 manifest | 2,000 | 0.0191 ms | 0.0473 ms |
| Verify the synthetic Ed25519 receipt through OpenSSL | 100 | 17.1814 ms | 20.5092 ms |

Reproduce the measurement with the bundled public fixture.

```sh
PYTHONPATH=src python3.12 evals/broadcast/benchmark_release_policy.py
```

Keep the current Python policy and established verifier for the offline gate.
The measured verifier path includes operating-system overhead. First establish a
host latency requirement and measure the complete approval, ledger and watchdog
workflow on representative owner-approved hardware. If isolation or latency calls
for a standalone Rust supervisor or verifier service, keep the same wire
contracts, run both implementations on the same fixtures, and measure startup,
p95, memory and restart recovery. Review MSRV, licenses, locked dependency trees,
native libraries, unsafe code, reproducible builds and the security patch process
before adding dependencies. Production host performance and Rust candidates remain
unmeasured. [Python-first architecture](../../architecture/ADR-0001.md)
