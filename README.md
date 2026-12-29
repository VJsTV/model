# VJs TV Intelligence

Independent, offline-first engineering and audiovisual intelligence for VJs TV.

This repository is the model and evidence layer; [VJsTV/website](https://github.com/VJsTV/website) remains the production product and broadcast source of truth.

**Language policy:** Python 3.12 is the primary language for ML, inference orchestration, evaluation and data contracts. Rust is reserved for security-sensitive and measured performance-critical components. FFmpeg remains an isolated media processor; the production website retains its Ruby, JavaScript and Cloudflare stack.

See the [master roadmap](https://github.com/VJsTV/model/issues/1). A standalone, synthetic-data-only implementation is being developed on a feature branch. Private research, model weights, media and secrets must never be committed.
