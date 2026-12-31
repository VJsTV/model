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
