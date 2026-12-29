# Independent evaluation foundation

Issue #15 and release gates #43 require that benchmarks distinguish **NOT_EXECUTED** from a measured failure or pass. This deterministic scorer uses frozen case IDs, entity-group holdouts, expected evidence and prohibited-outcome flags. It is intentionally not an actual model benchmark. All tests are synthetic and do not establish any accuracy for a real model.

Metric values return null when no case was executed. Missing cases, fabricated citations, unsupported attributions, false live claims, and policy violations block release. Real model qualification additionally needs performance thresholds, rights review, model digest, hardware/runtime measurements, independent reviewers, and sample-size uncertainty. These checks are a starting oracle, not permission to deploy.
