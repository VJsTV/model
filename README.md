# VJs TV Intelligence

Independent, offline-first engineering and audiovisual intelligence for VJs TV.

This repository is the model and evidence layer; [VJsTV/website](https://github.com/VJsTV/website) remains the production product and broadcast source of truth.

**Language policy:** Python 3.12 is the primary language for ML, inference orchestration, evaluation and data contracts. Rust is reserved for security-sensitive and measured performance-critical components. FFmpeg remains an isolated media processor; the production website retains its Ruby, JavaScript and Cloudflare stack.

See the [master roadmap](https://github.com/VJsTV/model/issues/1). A standalone, synthetic-data-only implementation is being developed on a feature branch. Private research, model weights, media and secrets must never be committed.

## Local development

Install CPython 3.12 with SQLite FTS5, GNU Make, and [uv](https://docs.astral.sh/uv/).
From the repository root, provision the locked development environment, then run the checks.

```sh
make setup
make check PYTHON=.venv/bin/python
make check-schemas
make demo PYTHON=.venv/bin/python
.venv/bin/vjstv doctor
.venv/bin/vjstv demo --trace
```

Dependency provisioning uses PyPI. The checks and commands run offline afterward.
The core package has zero runtime dependencies. CI's existing `make check` and
`make demo` also work directly with system Python 3.12. To build a wheel using the
locked build backend, run `UV_CACHE_DIR=.uv-cache uv build --wheel --no-build-isolation`
after setup.

The [v1 contract documentation](docs/architecture/wire-contracts.md) describes the
schema resources and synthetic replay.
