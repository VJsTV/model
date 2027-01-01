# Local model release qualification

A [v1 model release](../../src/vjstv/schemas/v1/model-release.schema.json) pins the code SHA, model, tokenizer,
runtime, evidence and policy digests, license review, embedding dimensions, evaluation digest and rollback target.
Keep approved bundles and private approvals in operator-controlled storage. The existing broadcast release system
owns broadcast hosts and deployment evidence. Model qualification selects a local bundle by capability.

1. Freeze the independent holdout before tuning and pin both the dataset and holdout digests. Run its observations
   under a reviewed `run_id`, timezone-aware `observed_at` and independent `runner_id`. The report digest binds
   the scored bundle and aggregates. Use the existing [core evaluator](../../evals/core/README.md).
2. Provide `QualificationPolicy` from the current authority. Its thresholds cover answer and abstention sample
   floors, accuracy, citations, retrieval, tolerated regression, report age and optional p95 latency. Both
   dispositions must be exercised. A replacement has a trusted baseline pinned by digest on the same freeze.
   Compare candidate and baseline overall and by domain. A missing measurement blocks a required gate.
3. An independent reviewer inspects the bundle, evidence admission, digests and evaluation. Use
   [approval v1](../../src/vjstv/schemas/v1/model-release-approval.schema.json) and sign `Approval.bytes_to_sign()`
   with the owner's local Ed25519 trust configuration. The receipt binds the candidate, qualification policy,
   action, current active digest, next generation and expiry. The builder, runner and reviewer are separate roles.
   The existing `OpenSSLEd25519Verifier` verifies the receipt under the trusted key.
4. Supply live `current_policy`, `reviewer_allowed` and `artifact_ready` callbacks to `ModelQualification`.
   `artifact_ready` verifies staged digests, license status, runtime smoke tests and current source grants, including
   withdrawal. Also supply an independent `ActivationAuthority`. Its checkpoint pins the capability, release
   generation, manifest digest and full signed receipt digest. The owner must manage its credentials, storage
   and retention separately from the selection database.
5. The gate commits the signed receipt to the private selection database before advancing the checkpoint with
   a compare-and-set. An interrupted advance leaves the previous checkpoint in force. Replay the exact stage
   and signature while the signed approval remains current. If the approval expires before the checkpoint
   advances, stage a newly named manifest and obtain a fresh approval.
6. `active()` requires a matching checkpoint and signed local record. It verifies the signature and checks
   current policy and evidence digests, reviewer eligibility, dimensions and artifact readiness before serving.
   Approval expiry limits the activation or rollback transition. Continued serving is governed by those live
   checks and by the checkpoint. Legacy history without a signed receipt and checkpoint requires requalification.

Unauthorized disclosure, fabricated artist attribution, unsupported commercial claims, false live claims, and other
policy violations block qualification regardless of aggregate score. The independent judge sets the safety flags.
The scorer also detects disallowed source IDs, disclosures during refusal and incomplete evidence bundles. Preserve
the project’s offline trust boundary by running the evaluator separately from candidate development.

## Rollback and recovery

Use the active release's recorded rollback target. Stage the prior artifacts, check current evidence and deny rules,
rerun the held-out evaluation against the resulting bundle, and obtain a fresh approval for `rollback`. A rollback
manifest names the previously approved target in `requalifies`. The code, model, tokenizer, runtime, license and
dimensions must match that target. Current evidence and policy digests are permitted to change, requiring the new
report and review. A failed stage or interrupted transaction leaves the local pointer intact. A stale release stays
unavailable when restored selection state conflicts with the live authority. The included
`SQLiteActivationAuthority` supports local rehearsal with two separately managed files. Keep the authoritative
checkpoint out of selection-database restores. Rolling back both files also rolls back the trust anchor.
An owner-qualified deployment needs an authority that meets its own restore and access requirements.

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_model_qualification.py -v
```

The offline replay exercises malformed manifests, wrong signatures, missing reviews, stale reports, strict safety
flags, regressions, revoked evidence, broken adapters, incompatible dimensions and interrupted rollback. Its
signature integration generates an ephemeral fixture key and uses the existing verifier. No product capability is
qualified by the synthetic run. Keep untested capabilities disabled until the owner and independent reviewers
approve the artifact, evidence, runtime and site-specific release evidence. [Release issue #43](https://github.com/VJsTV/model/issues/43)
