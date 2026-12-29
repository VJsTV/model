# Offline broadcast release policy

This policy prototype supports #5 and #32 without touching the actual streaming host. `ReleaseManifest` binds a channel, revision, immutable image and playlist digests, current rights grant revision, designated signer and expiry into canonical bytes.

The independent `SignatureVerifier` interface is a **trust boundary**. The production implementation must provide a security-reviewed Ed25519 or equivalent verifier in a separate, owner-controlled process, verified key rotation, anti-replay persistent state and signed attestations. No real verification keys are bundled here. Unit tests use a deliberately **non-cryptographic fake**, and their passing does not prove deployment security.

A release is rejected for expired status, wrong channel, replayed revision, stale rights grant, signer mismatch, missing verifier or rejected signature. This code cannot itself deploy, restart, sign or configure a stream. The operator must independently verify rights and authorize production actions.
