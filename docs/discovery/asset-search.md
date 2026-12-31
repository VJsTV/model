# Discovery and recommendation evaluation

The discovery service starts with the locally admitted preview catalogue for
the requested territory. It checks the current result scope and evidence again
after ranking. If authority changes mid-search, it retries once against the
fresh projection and then returns an empty result if authority is still in
motion. An asset ID takes precedence over similarity. Exact IDs remain
subject to typed facets and preview eligibility.

## Retrieval and placement

- Browse or apply creator, pack, kind, format, theme, alpha and software
  compatibility filters. Unknown alpha does not match true or false. Theme
  filters can use a reviewed technique ID from the entity graph.
- The lexical baseline scores title overlap and reviewed asset metadata.
  Hybrid mode also uses a versioned controlled vocabulary, optional
  provenance-bearing entity graph relationships and the optional timed
  retrieval stack. The graph adapter forces the graph's public view, then follows scoped production lineage and
  reviewed creator and technique links. Timed ranking accepts only clip
  evidence bound to the exact approved preview rendition, revision and
  content digest. Graph and embedding providers cannot add an otherwise
  ineligible asset. The review handoff pins the optional integration refs.
- Recommendation reasons carry evidence IDs and revisions. Multimodal
  reasons retain the clip identifier and recording-time range. Related
  results use disclosed creator, theme or graph relationships. New
  creators use the same admitted metadata and relations as established
  creators. No user tracking or popularity history is required.
- Collapse identical master bytes, then prefer one per creator before
  filling with additional distinct results. Promoted assets appear in a
  separate disclosed section. Eligibility, query filters and current
  placement evidence apply to that section. Placements never change
  organic order, and duplicates across sections are suppressed.

## Offline benchmark

```sh
PYTHONPATH=src:tests python3.12 evals/discovery/benchmark.py
PYTHONPATH=src:tests python3.12 evals/discovery/benchmark.py --timings
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_asset_discovery.py -v
```

| Mode | Recall@10 | nDCG@10 | No-result rate |
| --- | ---: | ---: | ---: |
| Lexical | 0.625 | 0.604 | 54.5% |
| Hybrid with controlled vocabulary | 1.000 | 0.958 | 27.3% |

Recall and nDCG are averaged across the eight nonempty judgment sets.
The no-result denominator also includes the three expected abstentions.
Both modes suppress the withdrawn or unavailable fixture items and the
unsupported artist/festival association. The hybrid result demonstrates
this synthetic vocabulary fixture. It does not qualify an embedding
model or predict user engagement or live play starts. The optional
integration rehearsal separately verifies actual graph, commerce and
timed retrieval contracts using those branches' fixtures.
[Benchmark judgments](../../evals/discovery/relevance.v1.json) · [Results schema](../../src/vjstv/schemas/v1/asset-discovery-results.schema.json) · [Issue #40](https://github.com/VJsTV/model/issues/40)

### Rehearse the optional integrations

The branch handoff was exercised against commerce `c1b6942`, catalogue
graph `519ab77` and timed retrieval `2c49d5e`. These refs are
independently reviewed. The default package and test suite have no import
dependency on them. To rerun against locally fetched upstream revisions,
create a disposable source overlay and run the integration module there.

```sh
integration_dir=$(mktemp -d)
git archive HEAD | tar -x -C "$integration_dir"
for ref in 519ab77 2c49d5e c1b6942; do
  git diff --name-only --diff-filter=AM -z origin/main..."$ref" -- src/vjstv evals tests |
    xargs -0 -r git archive "$ref" | tar -x -C "$integration_dir"
done
(cd "$integration_dir" && PYTHONPATH=src:tests python3.12 -m evals.discovery.integration_check)
```

The overlay verifies paid callback replay and refund withdrawal, creator
and technique citations from the public graph, and removal of a relevant
preview-bound clip after the vector index receives a tombstone.
[Graph retrieval #101](https://github.com/VJsTV/model/pull/101) · [Timed retrieval #109](https://github.com/VJsTV/model/pull/109) · [Commerce #82](https://github.com/VJsTV/model/pull/82)
