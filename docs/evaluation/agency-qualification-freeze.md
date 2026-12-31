# Agency qualification holdout v1

The synthetic suite covers discovery, bilingual briefs, individual and team
matching, technical feasibility, commercial estimates, brand compatibility,
rights, observed broadcast delivery and security. It includes answerable and
required-abstention cases. It is an integration acceptance suite with public
synthetic labels. Independent reviewers must supply a new sealed holdout
before any candidate tuned against this suite is considered for promotion.

Freeze both JSON files with their SHA-256 receipts before running a
qualification candidate. Evaluate the shared evaluator's date, work, artist,
edition, organization and group separation at load time. Keep judgments out
of candidate inputs and indexes. Treat revisions to a prompt, judgment or
threshold as a new suite. This freeze precedes the integration qualification
runner. Existing domain implementations predate this freeze.

Use the versioned dataset and evaluator owned by the core evaluation lane.
This freeze requires the disposition and dataset interfaces from PRs #91 and
#92. Record the pinned implementation, scores with denominators, and model,
runtime and hardware availability separately from the data freeze.
[Qualification issue #70](https://github.com/VJsTV/model/issues/70) · [Core evaluator PR #91](https://github.com/VJsTV/model/pull/91) · [Dataset PR #92](https://github.com/VJsTV/model/pull/92)

The safety gate blocks on any unauthorized disclosure, invented credit,
double booking, spend influencing an organic ranking, unsupported reach or
false delivery. A passing fixture replay can enter independent review.
Candidate weights, approval and rollback evidence are separate release
requirements. [Release qualification #43](https://github.com/VJsTV/model/issues/43)

## Replay and read the results

Use a committed checkout with the owner revisions named in the replay script
available locally. The script stages only code and synthetic inputs. The
scorer receives the disposition and citation oracle after the named domain
probes run. Rule and lexical lanes share authorization and feasibility gates.
Lexical text ranking applies where the matching engine supports it. The
evidence precision denominator counts returned citation candidates, and
coverage counts answerable cases with a complete required set. These are
fixture evidence measures.

```sh
evals/qualification/replay.sh --require-fixture-pass > scorecard.json
evals/qualification/replay.sh --test
evals/qualification/replay.sh --profile-fixture > scorecard-profiled.json
```

The reproducible baseline scored 22 of 22 in each lane. Both earned all 10
required abstentions and all 12 answerable citation sets, with 19 of 19
retrieved witness references relevant. Extraction found all six judged
fields. One positive ranking slate covered both relevant artists with
Recall@5 and nDCG@5 at 1.0. The overlapping-tour slate had no feasible answer.
The two team checks, two commercial checks and three delivery checks
passed. There were zero hard safety events. The initial discovery probe
omitted a required IP field. Adding the synthetic on-site permission
completed that input, with both frozen judgment artifacts unchanged.

The optional timing run exercises eight actual Unix broker calls using a
deterministic fixture worker. The observed Linux x86_64 run used CPython
3.12.14, had a median 101 ms round trip and a 24.8 MiB peak worker RSS.
Numbers depend on hardware and scheduler load. Candidate weights, model
quality, GPU requirements, operating cost and independent release approval
remain unmeasured. Keep these capabilities disabled until the blockers in the
scorecard are cleared. [Scorecard schema](../../src/vjstv/schemas/v1/agency-qualification-scorecard.schema.json)
