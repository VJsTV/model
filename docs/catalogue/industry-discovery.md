# International audiovisual discovery

The SQLite catalogue uses canonical entity IDs, authorized source revisions and
dated production credits. It supports study of multilingual creative identities,
institutions, festivals and territories. Artist names, collective memberships
and vendor specifications retain their own claims. Cross-collection joins
require admitted endpoints and explicit relationships.

## Query paths

- Use `discover` with `Kind.STUDIO` and a capability filter for large-scale
  installations. The credited studio must have an explicit production role on
  a project containing an installation with the verified capability. The
  explanation cites the studio credit, containment claim and installed system
  or technique. A person's unrelated project credit supplies no such path.
- Use `Query(..., features=(...))` to require up to four known technologies,
  techniques, capabilities, formats or institutions. Each result needs a
  qualifying path for every key. `role` and `since` narrow those paths.
- Use `find_creative_teams` with typed skills such as projection mapping
  specialist and real-time graphics developer. A candidate has distinct
  canonical people and a specific credit path for each role. By default all
  members must share a verified production. With that filter disabled the
  result is a potential combination without a shared-production claim.
  Availability, mandates and bookings require the separate private roster.
- Use `related_projects` with an admitted project ID. The result names the
  shared verified techniques and cites both sides. A technique can come from
  a directly linked production. Reported use, equipment compatibility and
  client associations supply no technique recommendation.
- Use `licensed_access` for asset-facing graph reads. It pins the graph claim,
  pack and asset revision to current, territory-scoped preview authorization.
  A commercial filter additionally needs a specific `RightsUse` and a live
  rights decision for the same rendition. Downloads and fulfillment remain
  under the catalogue and entitlement contract.

## Hybrid rank and revocation

The lexical and graph search runs offline without a model. An owner may
configure a local broker with the `embedding` capability and
`catalogue_discovery` purpose, then attach `BrokerTextSimilarity` using the
approved model digest, vector dimensions, license evidence and both query and
source admission checks. Only public, eligible node labels are sent to the
broker. The ranker compares up to 24 labels per query and drops matches below
the configurable cosine floor. The default is 0.65. Review that threshold
against the exact model and the intended query mix. It ranks lexical
candidates first for admission to that small set, then takes remaining
candidates in stable ID order. A busy worker, unavailable model, drift, timeout
or incompatible vector leaves the lexical and graph results available.

Fusion preserves exact identifiers, exact name matches and required evidence
paths. Cosine scores indicate similarity and add no factual claim, identity
merge, licence or credit. The response includes the contributing model digest
and reviewed model evidence. The graph rechecks the eligible projection before
returning results. SQLite FTS and compared vectors are request-local. Revoked
metadata cannot survive in a separate vector or lexical cache. The operator
must keep the live evidence and rights authority external to graph backups.

```sh
PYTHONPATH=src python3.12 -m evals.discovery.evaluate --industry
PYTHONPATH=src python3.12 -m evals.discovery.evaluate --query "large-scale installations" --kind studio
PYTHONPATH=src python3.12 -m unittest discover -s tests -p 'test_catalogue*.py' -v
```

The versioned industry judgments compare lexical rank, graph retrieval and a
deterministic local-embedding fixture. They record Recall@3, nDCG@3, abstention,
citation compliance and distinct credited roles and productions. Separate cases
cover namesakes, multilingual aliases, a new practitioner with sparse evidence,
and pre-ranking rights withdrawal. The synthetic embedding fixture is a control
for query routing and ranking. Approved native model and source coverage
measurements are separate release work.

## Acceptance and evidence

| Issue | Implemented and exercised | Evidence still needed |
| --- | --- | --- |
| #18, #19, #21 | Canonical media layers, reviewed identity and reversals, explicit production roles and dated affiliation checks | Admitted international collections and owner review |
| #20 | Cited installations and editions, typed programme windows, deadline separation, cancellations and timezone boundaries | Reviewed live programme imports and their revision authority |
| #22, #23 | Controlled technology and capability claims, typed temporal graph, stable SQLite imports, counts and evidence paths | Full product collection reconciliation with reviewed local source data |
| #24 | Existing verified media storage and restore contracts, plus live rights on asset graph projections | Approved storage integrations and restore evidence for the actual collection |
| #30, #31 | Local embedding interface for graph discovery, bounded score fusion, existing optional timed retrieval adapter | Review and promotion of the timed-media branch chain, approved models and annotated clip relevance |
| #40 | Structured, lexical, graph and fixture-embedding comparisons, cold start, identity ambiguity and rights filtering | Native relevance at production scale, play starts and observed discovery latency |
| #41 | Optional VJs Mag references via a public snapshot contract in its separate review | Owner-reviewed publication feed and link policy |
