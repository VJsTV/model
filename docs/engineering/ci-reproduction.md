# Offline CI diagnosis and reproduction

Supply a reviewed [CI run manifest](../../src/vjstv/schemas/v1/ci-run.schema.json) and a bounded local log reader.
The manifest pins the repository, source commit, event, workflow, job, check, reported conclusion, optional process
exit code and log SHA-256 with expiry. The caller owns the provenance check and keeps private artifacts outside Git.
`vjstv.ci.diagnostics.diagnose` checks admission before calling the reader, verifies the exact bytes, and rechecks
admission before returning. Missing, invalid, expired or withdrawn artifacts carry no findings.

The parser strips known sensitive values and control sequences before matching a finite diagnostic vocabulary.
Its [report](../../src/vjstv/schemas/v1/ci-diagnostic.schema.json) carries fixed summaries, likely causes, sanitized
line numbers and paths and symbols from an approved inventory. The parser reads structured Actions error annotations,
Python stack and test locations, and known diagnostic patterns for Liquid, dependencies, stale `_site`, keyboard
focus and API fixture assertions. A classified log supplies a hypothesis. The reported job conclusion comes from the
manifest. Build output, repository tests, an active deployment and observed playback have separate evidence requirements.

`vjstv.ci.impact.link_findings` resolves approved paths, lines and test symbols against the current repository index
at the run SHA. `plan_impact` walks incoming static dependency edges to find affected routes, files and tests.
It proposes scoped checks with their execution status left at `not_run`. Unresolved paths or a truncated traversal
receive the clean-build fallback. The workflow reference records the source used to construct the plan.

At the reviewed website SHA, the automated workflow has a dependency review job and a build/test job. The latter
provisions Node 24 and Ruby 3.3 with Bundler cache, runs `npm ci --ignore-scripts`, runs Jekyll clean and Jekyll build
under `JEKYLL_ENV=production`, then runs `npm test`. Browser focus and API fixture replay are separate optional checks.
The planner mirrors this order for review. The isolated reproducer executes registered local Python fixtures.
[Workflow source](https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/.github/workflows/security-quality.yml)

Use `vjstv.ci.replay.rehearse` with an approved `SourceSnapshot`, registered `FixturePlan` and capability-scoped
`RepositoryBroker`. It runs the baseline, gates patch proposals on an observed assertion failure, and reruns the same
plan with the proposal. [Replay receipts](ci-replay.v1.schema.json) bind the source SHA, snapshot, tested bytes, plan,
limits and proposal. A repaired fixture requires a confirmed isolated run, workspace cleanup and all planned assertions
matching under the same plan and resource limits. A baseline pass, failed proposal, timeout, denied grant or expired
artifact needs review. The exported unified diff is a proposal for human assessment.

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_ci_reproduction.py -v
```

Synthetic cases cover malformed Liquid, dependency resolution, stale generated output, browser focus, API failures,
missing logs and stale or withdrawn evidence. The sandbox test runs a heartbeat regression baseline and the proposed
fix against the same oracle. Ruby, Node, browser and product API checks remain planned until run separately on
operator-approved inputs. [CI issue #14](https://github.com/VJsTV/model/issues/14)

## Independent patch qualification

A passing reproducer establishes the behavior of one fixture plan. Run a
separate registered holdout on the exact proposed bytes before calling a
repair qualified for review. The qualification API uses the existing broker,
requires the same target path and function with disjoint arguments, and
compares source SHA, patch digest, fixture digest, limits and cleanup
receipts. Authority is rechecked through execution. Holdout regressions,
withdrawal, unavailable isolation and inconsistent receipts block fixture
qualification.

```sh
PYTHONPATH=src python3.12 examples/engineering/repair_qualification.py --require-complete > repair-scorecard.json
```

The versioned, SHA-pinned suite freezes six fixture decisions. The replay
classified all six correctly, withheld three proposals, and tested three
deterministic repair candidates. Two passed the independent holdout. One
constant-return shortcut passed the reproducer and failed the holdout. The
scores concern synthetic fixtures. Human acceptance and broader native
product regression tests remain unexecuted. Any proposed website edit still
requires product review. [Acceptance audit](foundation-audit.md) · [Report schema](../../src/vjstv/schemas/v1/engineering-repair-qualification.schema.json)
