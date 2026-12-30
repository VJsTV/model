# Independent evaluation foundation

Issue #15 and release gates #43 require that benchmarks distinguish **NOT_EXECUTED** from a measured failure or pass. This deterministic scorer uses frozen case IDs, entity-group holdouts, expected evidence and prohibited-outcome flags. It is intentionally not an actual model benchmark. All tests are synthetic and do not establish any accuracy for a real model.

Metric values return null when no case was executed. Missing cases, fabricated citations, unsupported attributions, false live claims, and policy violations block release. Real model qualification additionally needs performance thresholds, rights review, model digest, hardware/runtime measurements, independent reviewers, and sample-size uncertainty. These checks are a starting oracle, not permission to deploy.

## Shared scorer contract

`Case.disposition` defaults to `answer`. An `abstain` case supplies an exact
reason code and admits zero citations. Its prediction may use the reviewed
refusal text or an empty result with that reason. An answer case can specify
citations mandatory for all paths and alternative complete citation bundles.
Legacy `expected_evidence` remains an allowlist for nonempty citations.

Accuracy uses executed cases. Citation accuracy uses executed answerable cases
and returns null when that denominator is zero. False answers and false refusals
have separate counts. Retrieval precision measures relevant retrieved items;
coverage measures complete retrieval on answerable cases with a reported retrieval
attempt. Missing predictions and unexecuted cases block a complete score. Safety
flags require independent adjudication. Unauthorized disclosure, unsupported
commercial claims, fabricated attribution and false live claims block promotion.
