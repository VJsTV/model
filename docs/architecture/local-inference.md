# Local inference boundary (issue #12, partial)

The stdlib gateway ships with the kill switch off unless an operator explicitly supplies an enabled policy and an evidence admission callback. It accepts a configured SHA-256 model identifier, applies byte and output-token-request budgets, permits only reviewed public evidence, and has a single non-blocking admission slot. No remote fallback or executable tool is available.

The Unix-domain transport uses a four-byte network-order unsigned length followed by UTF-8 JSON. The isolated operator-provisioned broker receives schema_version, model_digest, task, purpose, max_output_tokens and evidence (id, revision, text). It returns exactly model_digest and claims (each id, revision, quote). The gateway verifies that each quote literally occurs in the admitted source and checks all sources and grants again before returning. An empty result, changed source, invalid data or timeout abstains. Quotes are untrusted evidence, not instructions; their selection does not prove relevance or factual correctness. The token limit is a request to the broker, not a measured usage guarantee.

This is a broker client, not a llama.cpp/MLX server or model attestation system. A future adapter must bind the supplied digest to verified local weights, pin runtime and license, enforce process isolation, disable networking, enforce token quotas and cancellation on the server, and document socket filesystem permissions. Client timeout closes its socket but does not prove server-side cancellation. The injected test transport must itself respect deadlines. No weights or real private evidence are accessed here. No content should be logged; the receipt exposes only a byte count and status in addition to the answer and configured digest.

Run make check and make demo with Python 3.12. Tests use synthetic text, fake adapters and a local Unix socket.

## Runtime configuration

`vjstv runtime list` shows the profile IDs and their approved purpose. The
default `fixture-cpu` profile runs the deterministic `vjstv demo` in-process.
Broker profiles select an operator-provisioned engine behind the existing Unix
socket protocol.

| Target | Profile IDs | Host preflight |
| --- | --- | --- |
| CPU | `fixture-cpu`, `llama-cpp-cpu` | Python fixture, or Linux/macOS with Unix sockets |
| Apple Silicon | `mlx`, `llama-cpp-metal` | Native arm64 macOS and Unix sockets |
| NVIDIA | `vllm`, `llama-cpp-cuda` | Linux, Unix sockets and a visible NVIDIA control device |

Save broker settings in a local ignored file such as `private/runtime.toml`.
Replace the example digest with the identifier approved for your local model.

```toml
schema_version = "1"
profile = "llama-cpp-cpu"

[broker]
socket_path = "/absolute/path/to/operator-broker.sock"
model_digest = "sha256:0000000000000000000000000000000000000000000000000000000000000000"
timeout_seconds = 5
max_input_bytes = 32000
max_output_tokens = 256
```

Run `vjstv runtime check --config private/runtime.toml` for preflight. Exit 0
means the fixture is available or the selected host and socket path passed
inspection. Exit 1 indicates an unavailable host or socket. Exit 2 indicates
invalid configuration. Broker protocol, driver, runtime, license and model
qualification require separate verification.

Python callers can use `load_config` and `build_local_gateway` in
`vjstv.runtime`. The caller supplies both the evidence admission function and
the kill switch. Configuration files select the engine profile and budgets.
They grant no evidence access and cannot enable inference on their own.
