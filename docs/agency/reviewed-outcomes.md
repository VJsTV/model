# Reviewed matching outcomes

The local store records candidate eligibility and actual shown position
separately. It also records shortlist membership, artist response, client
decision, completion, cancellation reason and reviewed satisfaction. Retention,
policy and model revision, a reviewed evidence source and current permission
apply to each exposure. A different reviewer verifies the outcome. Keep this
private store in an owner-only directory outside Git. Reviewed preferences
record a specific format, territory or schedule choice with separate evidence.
Corrections advance the review revision and are subject to the same evidence checks.

Unshown artists and unanswered invitations remain unknown in the label set.
A budget mismatch, geographic constraint, cancellation or disputed judgment
does not establish poor creative fit. A negative creative-fit label needs an
explicit reviewed creative-fit decision. Positive labels require independently
reviewed completion and satisfaction. The project adapter checks an exact final
client acceptance and still-current milestone evidence. An older completion
entry without independent proof requires re-review before it supplies a label.
The read-only replay excludes paid
placement records and features that were unavailable when the choice was shown
or the eligibility decision was made. It rebuilds from the current admitted
records after withdrawal. The host supplies the live withdrawal register on
restore so records from an older copy cannot re-enter the replay.

The replay splits labelled records by decision time, requires calibration
reviews to have been available at the cutoff and checks artist, project, organization,
edition, campaign and slate separation. Unshown and unjudged examples inform
coverage accounting without entering the ranking denominator. Rejection reasons
with small counts are suppressed. The report measures observed artist exposure,
cold-start coverage, reviewed label counts, Recall@5, nDCG@5 and explicit
positive and negative errors for the two fixed rules.

[Issue #69](https://github.com/VJsTV/model/issues/69) · [Outcome and replay schemas](../../src/vjstv/schemas/v1/reviewed-agent-outcomes.schema.json)

```sh
PYTHONPATH=src python3.12 -m evals.agency.reviewed_outcomes_replay
make check PYTHON=python3.12
make demo PYTHON=python3.12
make check-schemas
```

The versioned synthetic fixture contains two holdout slates with four judged
examples. Baseline nDCG@5 is 0.630930, and the fixed verified-fit rerank reaches
1.000 on that fixture. Recall@5 is 1.000 for both. One of two eligible cold-start
artists was shown. Removing one consented synthetic exposure rebuilds the
artifact and removes one holdout judgment. These runs exercise the evaluation
contract. Model training and promotion require independently assigned reviews
under [issue #43](https://github.com/VJsTV/model/issues/43).
