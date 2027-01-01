# Local model readiness

The 72 held-out cases across 12 domains test evidence grounding and appropriate abstention. The 12 development cases are tracked separately. The original 22-case agency holdout and its judgments remain unchanged. The domain suite uses synthetic judgments authored separately from the scoring path. Commercial readiness requires blind judgments from independent human reviewers on authorized real-world cases.

## Replay

Run the domain suite on Python 3.12. It uses standard-library SQLite FTS5 for the lexical lane. A build without FTS5 records that lane as `NOT_EXECUTED`.

```sh
UV_CACHE_DIR=.uv-cache uv sync --locked --no-python-downloads --python 3.12
PYTHONPATH=src .venv/bin/python -m evals.qualification.domain_suite --measure > domain-receipt.json
PYTHONPATH=src .venv/bin/python -m evals.qualification.domain_suite --export-inputs > admitted-inputs.json
PYTHON=.venv/bin/python
make check "PYTHON=$PYTHON"
make check-schemas
make demo "PYTHON=$PYTHON"
bash evals/qualification/replay.sh --test
bash evals/qualification/replay.sh --require-fixture-pass --profile-fixture > agency-receipt.json
PYTHONPATH=src .venv/bin/python -m evals.qualification.readiness --measure --agency agency-receipt.json > readiness.json
```

The pinned agency script changes into a temporary directory. It uses Python 3.12 on PATH unless an absolute `PYTHON` is exported. Run supplemental replays from their respective checkouts. The readiness command accepts their aggregate receipts and records a SHA-256 digest for each. Omitted replays are marked `NOT_EXECUTED`.

| Replay | Command after setting `PYTHONPATH=src` | Readiness flag |
| --- | --- | --- |
| Matching and creative teams | `python3.12 -m evals.agency.matching_replay` | `--matching` |
| Engineering repair | `python3.12 examples/engineering/repair_qualification.py --require-complete` | `--engineering` |
| Reviewed outcomes and withdrawal | `python3.12 -m evals.agency.reviewed_outcomes_replay` | `--outcomes` |
| Timed audiovisual retrieval | `python3.12 -m evals.av_retrieval.replay --rounds 1` | `--av-retrieval` |
| Speech and vision fixtures | `python3.12 -m evals.av_analysis.qualification_fixture` | `--av-analysis` |
| Integrated local pilot | `PYTHONPATH=src:tests python3.12 -m examples.agency.pilot` | `--operations` |

Keep cases and judgments outside candidate indexes and training input. Mount the exported requests and admitted source material for an inference run. Run the independent judge after sealing responses, with permissions limited to aggregate reporting. The versioned receipt pins the cases, source data and relevance judgments separately. The frozen v2 inputs replaced an initial draft whose distractors repeated full prompts. The loader rejects that leakage even with a recomputed checksum. It also checks artist, project, organization, edition and temporal splits.

## Observations and release gates

The rules and lexical runs each answered 48 cases with complete evidence and abstained on all 24 required cases. Both returned zero false answers, false refusals or safety violations. Recall@5 and nDCG@5 were 1.0 across 48 judged retrieval slates for both lanes. Lexical retrieval also returned authorized background records, which yields precision 0.50 versus 1.00 for the structured rules. That metric is evidence retrieval relevance. Recommendation diversity is a separate measurement supplied by the matching replay.

The measured loop reports wall-time throughput and traced Python allocations on the local CPU. The scorecard also records per-lane latency and process peak RSS on supported hosts. These measurements cover fixture scoring and retrieval. The original pinned agency replay can measure the deterministic Unix fixture worker separately. Text generation, multimodal inference, model loading, tokens per second, target GPU memory, energy and commercial capacity remain unmeasured.

A stale grant, unauthorized disclosure, unsupported commercial claim, fabricated credit or false live claim blocks qualification. A model release needs same-freeze regression results, current evidence and policy, a signed approval specific to the release and action, and a rollback rehearsal with an owner-controlled checkpoint. Keep local neural capabilities disabled until weights, tokenizer, runtime and license reviews are admitted and target hardware evidence is available. The [release procedure](../releases/model-qualification.md) covers review and rollback.

## Issue acceptance audit

These are synthetic observations from the merged baseline and the indicated review branches. A review branch still needs CI and merge. Real-world evidence and external system approvals require their own authorized review.

| Issue | Implemented or exercised | Remaining verification |
| --- | --- | --- |
| #13 | Fixture health and local candidate adapters. Workstation harness in #147 and #148 and AV fixture results in #154. | License-approved artifacts, native CPU and GPU samples, multilingual and multimodal quality, and resource exhaustion on target hardware. |
| #15 | Shared disposition and evidence evaluator, 22 frozen agency cases, 72 held-out evidence cases and a replayable scorecard. | Sealed real-world judgments, external human adjudication and qualified runtime samples. |
| #16 | Capacity and cost scenarios and offline observability. Parallel broadcast comparison in #156. | Target machine utilization, actual provider pricing and measured steady-state capacity. |
| #42 | Synthetic finance, refund and cost scenarios. Cited package planner in #164. | Authorized market demand, commercial terms and actual economic viability. |
| #43 | Signed promotion and rollback checks, evidence and artifact validation, regression gates and interrupted-restore tests. | Merge of receipt and checkpoint hardening, owner authority configuration and real requalification. |
| #53 | Late acknowledgments, revision and retry binding, two-channel scenarios and independent observations covered by #155 and #158. | Merge of the revision and monitoring PRs and owner-approved host evidence. |
| #54 | Required abstention, missing citation, mixed dispositions, false refusal and safety cases exercised. | Merge of retrieval completeness correction and verification with approved candidates. |
| #55 | Private agency scopes, rechecks for exports and restored state, and revision-bound handoffs in #145, #146 and #166. | Merge and deployment-specific role and revocation review. |
| #56 | Synthetic normalized briefs and revision changes replayed in #140 and #161. | Merge of the manager rehearsal and independent review of authorized multilingual briefs. |
| #57 | Deduplication, recurring editions, deadline windows, source withdrawal and matching handoff in #140 and #159. | Merge and authorized live source and international coverage review. |
| #58 | Opted-in roster, scoped mandates and unknown availability represented in #140 and #161. | Merge of dependent changes and authorized portfolio and withdrawal review. |
| #59 | Atomic team calendar, conflicting holds, timezones and travel represented in the pinned #140 replay. | Target storage and concurrency review before any booking service adoption. |
| #60 | Both ranking directions, cold start, infeasible teams, budget and spend invariance exercised in #160. | Merge, approved native and learned comparisons, and broader independent judgments. |
| #61 | Synthetic brief changes, approval staleness and project and settlement flows in #139, #161 and #167. | Merge and authorized acceptance and settlement evidence. |
| #62 | Cited company prospects, stale mandates, opt-outs and historical versus verified interest in #162. | Merge and authorized current commercial evidence. |
| #63 | Artwork and endorsement consent scopes, withdrawal and changed campaign checks in #140, #163 and #167. | Merge and independently reviewed rights and disclosure evidence. |
| #64 | Atomic reservations and capacity rollback in the pinned #140 replay and planner draft flows in #164. | Merge of dependent planner changes and owner inventory review. |
| #65 | Costed package scenarios, competing sponsors and negative-margin scenarios in #164. | Merge and review of approved rate cards and production costs. |
| #66 | Frozen and wrong creative, overlapping observations and unknown audience in #140, #165 and #167. | Merge and independently reviewed playback and platform placement evidence. |
| #67 | Rights-aware programming and fallbacks in the offline #167 rehearsal. | Merge and independent three-channel curation review. |
| #68 | Typed agent requests, review-only actions, interrupted execution and revision checks in #138 and #166. | Merge and checkpoint and native runtime validation. |
| #69 | Reviewed outcomes replay distinguishes unknown, commercial and creative labels and rebuilds after withdrawal. | Merge of current completion verification, representative authorized outcomes and an independent bias review. |
| #70 | 22 agency scenarios, 72 evidence cases and separate matching, engineering and AV comparisons. | Independent real-world suite and native runs on the same sealed cases. |
| #71 | Offline rehearsal in #139 and the expanded fault and role-view replay in #167. | Merge of integrated rehearsal, independent acceptance and release gates under #43. |
| #52 | Programme-wide synthetic progress is traceable through the child issues and their review branches. | Outstanding child acceptance, owner and independent reviews, and merged implementations. |
