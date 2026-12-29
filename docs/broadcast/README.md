# Broadcast control-plane simulator

This is a **purely offline** simulation to support issues #33–35. It does not run FFmpeg, Docker, Cloudflare or any streaming API. `Slot` holds half-open timezone-aware schedule intervals and rejects overlaps or uncleared assets. `Scheduler` stages immutable desired revisions, proposes (but never executes) an apply, requires successful acknowledgment plus advancing media frames, uses bounded retry/backoff and escalates after exhaustion.

The model deliberately distinguishes scheduler process health from observed playback. A fresh heartbeat alone is insufficient to classify a channel as live.

**Unimplemented / requires independent review:** signed release authentication, per-asset rights evaluator integration, persisted lease recovery, actual frame-probe oracle, audited control-plane API, full failover policies, stress and timing benchmarks. This simulator is not authorization to modify production broadcasting.
