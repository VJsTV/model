# Isolated fixture execution

`run_fixture` requires its own tool capability and an owner-configured fixture ID.
The local registry binds the ID to one admitted Python source file, one function,
small scalar inputs, and a parent-side result oracle. Only a fixed Python worker
command is registered. Tool calls carry no shell text, arbitrary arguments,
interpreter choices or host paths. A proposal run accepts an existing proposal ID
and checks that its edit belongs to the selected fixture file.
[Source broker](source-broker.md) · [Sandbox issue](https://github.com/VJsTV/model/issues/9)

## Worker boundary

The broker creates a private disposable directory and stages the selected source
and approved inputs in a read-only job file. It starts an approved Python 3.12
executable in isolated, no-site, no-bytecode mode with an empty inherited
environment and closed extra descriptors. The trusted bootstrap reads the job
into memory, sets memory, CPU, core-dump and file-size limits, and loads a
thread-wide, default-deny seccomp filter through `libseccomp.so.2`.

The filter has a short syscall allowlist for runtime memory, time and the inherited
pipes. Source code runs after confinement. File opens, sockets, process creation
and executable launches are outside the allowlist. The worker receives only one
admitted source file and the approved test arguments. Its readiness marker travels
through a separate descriptor that closes before fixture code starts. An
unavailable filter or unsupported runtime produces an explicit unavailable receipt
and withholds execution.

The runner permits one active fixture per instance. It supervises wall time and
cancellation, bounds combined stdout and stderr, kills and reaps a stopped worker,
and removes the private job directory. Defaults are 2 CPU seconds, 128 MiB of
address space, 3 seconds of wall time and 8 KiB of output. Approved operators
can choose bounded limits at runner construction. These are Linux controls for a
non-root worker using libseccomp. Other platforms can use the source broker and
require an independently qualified backend for execution.

## Test and patch receipts

The parent stores the expected outputs and checks the bounded response from the
worker. A successful process exit by itself produces no passing evidence. The
[v1 execution receipt](execution-receipt.v1.schema.json) identifies the source
commit and snapshot, tested file digest, fixture plan, patch digest and paths,
limits, results, exit status, confirmed isolation and cleanup. It omits raw
subprocess output. The receipt covers the fixture behavior observed under those
limits. Product rollout requires separate source review and appropriately scoped
integration tests.

Run the synthetic Git rehearsal on non-root Linux with Git and libseccomp.

```sh
PYTHONPATH=src python3.12 examples/engineering/sandbox_demo.py
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_sandbox_runner.py -v
make check
make demo
```

The deterministic planner pinpoints the heartbeat-only decision in the fixture
repository. It exports a unified diff, receives a passing receipt for the proposed
fix and checks that the original checkout remains clean. It uses no model weights.
The fixtures also check denied socket creation, blocked host reads, no inherited
environment, blocked process creation, output and resource limits, termination and
workspace cleanup. The replay covers the sandbox and the synthetic repair portion
of the engineering workflow. [CI replay issue](https://github.com/VJsTV/model/issues/14) · [Engineering integration issue](https://github.com/VJsTV/model/issues/17)

## Python and native policy evaluation

A synthetic profile on Linux x86-64 and Python 3.12.14 measured the following
after one warm-up per operation. The fixture run includes Python startup,
kernel-policy setup, execution, process collection and workspace cleanup.

| Operation | Samples | p50 | p95 |
| --- | ---: | ---: | ---: |
| Literal search | 1,000 | 0.0019 ms | 0.0027 ms |
| Digest-bound patch proposal | 1,000 | 0.0132 ms | 0.0302 ms |
| Isolated fixture execution | 25 | 48.6111 ms | 62.8658 ms |

Reproduce the profile with `PYTHONPATH=src python3.12 evals/engineering/sandbox_profile.py`.
Keep Python orchestration and the existing native seccomp library for this
fixture scale. Policy overhead was small in the measured workload. A future
native executor evaluation should start with a defined host latency or throughput
budget and compare the same isolation, deadline, receipt and cleanup behavior.
Review dependencies and host controls before integrating it. [Python-first architecture](../../architecture/ADR-0001.md)
