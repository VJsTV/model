# Independent core holdout

`holdout.v1.json` is a public synthetic replay frozen in its own commit before the
baseline runs. The SHA-256 sidecar pins its bytes. Five domains each have an
answerable case and a required abstention. The frozen dataset includes earlier
training and retrieval examples to exercise separation. Use opaque, canonical
work, artist alias-family, edition and organization IDs. Record every applicable
ID for a case. Use the evaluation authority's separate digest pin before tuning.

`Dataset.load` checks exact bytes, identity and group overlap, duplicate case IDs,
normalized input fingerprints and the temporal cutoff. All development, training
and retrieval rows precede the cutoff. Holdout rows fall between the cutoff and
freeze. Fingerprints catch exact normalized duplicates. Aliases, semantic
paraphrases and completeness of the declared corpora require independent review.
Keep blind holdouts and private corpora out of Git and out of feature builders'
optimization inputs. This public fixture supplies contract regression coverage.

Session 30 can author agency cases using the [dataset schema](../../src/vjstv/schemas/v1/evaluation-dataset.schema.json)
and convert independent judgments to `Observation`. The scorer takes explicit
answer or abstention oracles, mandatory evidence and complete alternative bundles.
An optional retrieval allowlist admits irrelevant documents to retrieval while
keeping them ineligible as citations. Predicted safety flags must come from the
independent judge. `evaluate` emits a content-free [report](../../src/vjstv/schemas/v1/evaluation-report.schema.json)
with freeze, bundle and runner identities, per-domain raw counts, and measured
latency quantiles. Missing observations preserve the original denominator and
block promotion. The report keeps prompts, answers and private sources local.

```sh
PYTHONPATH=src python evals/core/baselines.py --output /tmp/core-evaluation.json
```

| Synthetic baseline | Correct / executed | Valid evidence / answerable | Correct abstentions | False answers |
| --- | ---: | ---: | ---: | ---: |
| Deterministic lookup | 5/10 | 5/5 | 0/5 | 0 |
| Lexical retrieval | 5/10 | 0/5 | 0/5 | 10 |
| Grounded policy fixture | 10/10 | 5/5 | 5/5 | 0 |
| Model alone | NOT EXECUTED | NOT EXECUTED | NOT EXECUTED | NOT EXECUTED |

These ten cases exercise the evaluator. Native-model and product accuracy,
patch acceptance and time to acceptance remain unmeasured. Use independently
reviewed real-world samples and fresh approval before making a release decision.
[Evaluation issue #15](https://github.com/VJsTV/model/issues/15)
