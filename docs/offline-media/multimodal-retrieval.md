# Timed multimodal retrieval

Build clips from the timed media interfaces in PR #106. Each clip has a
recording clock, rendition, asset digest and current grant revision. Its
lexical fields cite reviewed source and span evidence. Use `reviewed_caption`
for independently approved recognition cues. The search broker checks the
caption grant and model provenance on each read. A new source or extraction
revision needs a new binding before old embeddings can participate.

The read-only bridge accepts a fresh permission-filtered `GraphRead` from
PR #101. Supply the verified production key for the clip. Graph context
comes from reviewed use, technique, aesthetic or format claims and includes
the production, relationship and vocabulary evidence. Graph reasons are
marked as production context. Their timestamps identify the returned clip's
location in the recording. They do not attest to when a particular tool or
technique was visible.

## Ranking and authorization

The lexical baseline builds a temporary FTS5 index from admitted labels,
descriptions and captions. It does not open stored vectors. Exact cosine and
the optional sign-bucket control compare vectors in their pinned spaces.
Hybrid retrieval fuses the ranks of lexical matches, verified catalogue
context and modality-specific vector matches with reciprocal rank fusion.
The query's modality preference changes its weighting. A bounded local
reranker uses overlap with admitted terms. Exact clip IDs take precedence.
The response collapses substantially overlapping time windows within the
same recording and rendition.

Entity and rights filters run before retrieval, scoring and explanations.
Absent modalities fall back to eligible evidence. The response exposes
recording milliseconds, an edition ID, scoped reasons and exact evidence
revisions. The application adds a seek timestamp only with an admitted
playback reference, explicit clock mapping, matching rendition and current
view grant. It never assembles provider URLs from a segment time. Search by
example uses live vectors from the selected admitted clip and excludes it
from the similar results.

Media analysis and catalogue contracts stay unchanged. Catalogue context is
optional until PR #101 and the timed-media stack are integrated together.
No hosted inference, public preview generation or model auto-promotion is
part of the search path.

## Synthetic comparison

```sh
PYTHONPATH=src python -m evals.av_retrieval.replay
VJSTV_TEST_MEDIA_RUNTIME=1 make check
make check-schemas
make demo
```

The reproducible suite compares lexical, exact cosine, sign-bucket cosine
and hybrid retrieval across geometric abstraction, architectural projection
mapping, responsive visuals, immersive environments, creative coding,
caption and audio queries. A relevant ranked result needs at least 0.5
temporal intersection-over-union with a judged interval. Alternative edits
count once per recording. The suite also checks a withheld clip.

In a local run over 66 synthetic clips and 70 vectors with 54 distractor
clips, hybrid improved Recall@3 from 0.625 to 0.938 and nDCG@3 from 0.732 to
0.953 against lexical. Exact and sign-bucket cosine both scored 0.938 recall
and 0.828 nDCG. Median query time was 5.3 ms for lexical, 24.3 ms for exact
cosine, 28.6 ms for sign-bucket cosine and 25.8 ms for hybrid. The vectors
held about 8.8 KiB of components and occupied 128 KiB in SQLite including
provenance and indexes. The report includes p95 time, traced Python memory,
and storage bytes. Native SQLite memory is outside the Python trace.

The fixture uses authored vector features to verify ranking behavior. These
numbers do not measure learned embedding quality or production capacity.
Keep exact cosine as the baseline. Qwen3 text and VL embeddings, CLAP and
learned rerankers require approved artifacts, compatible local adapters and
independent qualification before use.

[Query schema](../../src/vjstv/schemas/v1/timed-clip-query.schema.json) · [Result schema](../../src/vjstv/schemas/v1/timed-clip-results.schema.json) · [Issue #31](https://github.com/VJsTV/model/issues/31) · [Catalogue PR](https://github.com/VJsTV/model/pull/101)

## Analysis-to-search handoff

A reviewed analysis report can supply `reviewed_observations` with its exact
report digest and independent review evidence. Measured patterns, significant
audio events and observed sample movement become facet and lexical claims on
their supported intervals. Vision-language suggestions stay outside this path.
Results retain the full clip span and a separate matched span. Where an
independently authorized edition clock exists, the seek point uses the
matched interval. Production context still needs an exact reviewed
`ProductionBinding` for the clip source, production kind and production ID.

`VisualDescriptor` offers a versioned CPU baseline for approved images and
video excerpts. It uses color distributions and changes over ordered samples.
Its vector space is deliberately separate from neural model spaces. The
optional `BrokerAudioEncoder` requires the approved local CLAP capability
from #147. It uses at most two seconds of admitted mono PCM, resampled from
16 kHz to the pinned 48 kHz recipe. Resampling does not recover discarded
high frequencies. The adapter does not treat an audio vector as a text
embedding. Recheck derivative permissions when reading or returning cached
vectors, and retain the independent revocation ledger across restores.
