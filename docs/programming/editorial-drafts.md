# Editorial programming drafts

The curator supplies approved channel rules, slots, appearance history and an
evidence-backed catalogue. The planner checks access before loading candidates.
It verifies the exact edition, rendition and territory against the shared
broadcast rights engine. Rights must cover the proposed runtime. Missing required
captions, unknown or restricted warning metadata, regional limits and missing
appearance evidence cause review.

Editorial and scheduled premiere commitments receive protected capacity before
organic recommendations. A paid placement keeps its explicit sponsorship label
and is excluded from organic scoring and coverage. Organic ranking considers
theme, runtime, repeat spacing, artist appearance limits and diversity in
artists, projects, techniques and regions. The bounded deterministic search
maximizes proposed duration before editorial fit. The manual baseline uses the
same admission and safety constraints. Its assignments stay fixed.

A replacement starts from a documented cancellation or interruption. It fits the
current slot and preserves other currently admissible assignments. A cancelled
premiere can receive an organic replacement draft after rights and accessibility
checks. A protected editorial or sponsor slot needs a separate human decision.
The output is a draft with citations and explicit gaps. The optional playlist
adapter rechecks the proposal and produces unsigned owner-side programme entries.

[Issue #67](https://github.com/VJsTV/model/issues/67) · [Programming schemas](../../src/vjstv/schemas/v1/editorial-programming.schema.json)

## Three-channel replay

```sh
make check PYTHON=python3.12
make demo PYTHON=python3.12
make check-schemas
PYTHONPATH=src:tests python3.12 -m evals.broadcast.editorial_programming_replay
```

The versioned synthetic day includes a cancelled premiere, a region restriction,
an expired replay, a protected editorial block and an explicitly labelled paid
block. The replay compares scheduled organic seconds, unresolved gaps, repeats
and eligible artist exposure. Changing sponsor spend leaves the complete
organic output identical. The ranking is a deterministic development baseline.

To rehearse the read-only playlist handoff against the scheduling owner's
[pinned branch](https://github.com/VJsTV/model/pull/111):

```sh
replay_dir=$(mktemp -d)
git archive HEAD | tar -x -C "$replay_dir"
git archive 8f9bbf0 src/vjstv/broadcast.py src/vjstv/broadcast_schedule.py | tar -x -C "$replay_dir"
(cd "$replay_dir" && PYTHONPATH=src:tests python3.12 -m evals.broadcast.editorial_playlist_integration)
```
