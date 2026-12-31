# Audiovisual catalogue graph

The graph stores opaque `(kind, id)` keys in SQLite. A work, performance, recording, media edition,
asset and timed scene keep their own IDs. Festival editions refer to their series and programme separately.
Projects connect installations and exhibitions to evidence about venues, commissions, equipment, techniques and
creative decisions. The graph carries catalogue references to assets and scenes. Media and segment contracts own
playback grants and timed media metadata.

[Version 1 manifest](../../src/vjstv/schemas/v1/audiovisual-graph.schema.json) · [Graph issue #23](https://github.com/VJsTV/model/issues/23)

## Staging and ownership

`Snapshot.parse` validates the wire format. `audit` is a trusted staging operation which reports duplicate
IDs, conflicting evidence, dangling links and taxonomy or containment cycles. It accepts a typed snapshot
and reports claim IDs for review. `Catalog.replace` checks admission, expected generation and foreign keys
in an atomic replacement. Identical current imports are idempotent and historical revision IDs cannot be
reused. The private import receipt reports stored counts independently of query eligibility. Use a separate
private database per authorization domain. Derive and retain current authorization outside the catalogue,
including when restoring it from backup.

Creative IDs and the identity snapshot digest come from the Session 12 identity contract. Graph reads use
the current `ProductionView` for credits and affiliations. A graph node uses the same opaque ID as its owner.
Aliases remain evidence-backed claims and cannot form joins. A reviewed redirect can affect an admitted
credit and splitting the redirect restores its original routing. The raw source identity and approval-backed
credit claim stay traceable. Catalogue records never infer credits from affiliation, tool support, or client
involvement. The Session 12 interfaces are consumed without modification.
[Identity handoff](creative-identity.md) · [Production credit handoff](production-credits.md)

## Read semantics

Each request supplies a date and explicit record, evidence, and creative-claim policies. A graph read admits
nodes first, then aliases and links with eligible endpoints. It evaluates scoped protective restrictions
even when the dispute itself is private. A missing or withdrawn target invalidates paths that need it.
Validity uses half-open calendar dates. An occurrence date records when a fact happened. Authorization
uses the request date. Use a fresh read per request and recheck policy before reusing
or exporting results.

Technology links distinguish verified use, reported use, compatibility and requirements. Requirements can
carry a version and a structured metric with an explicit unit. Technique, capability, format and aesthetic
links use separate controlled relationships. Requirements and vendor compatibility alone supply no evidence
of experience. Query traversal returns the admitted edge claims and exact source revisions. It bounds hops,
exploration and result count. The current fixture uses synthetic sources. Product collection imports and
coverage comparisons require reviewed local source snapshots.

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_catalogue_graph.py -v
make check-schemas
```

Museums and cultural institutions have first-class graph identities. An official
programme can name a host, a venue can name its operator and a project can cite
its commissioning institution. Search uses the explicit programme and host
chain to describe festival experience. Operating a venue or commissioning a
project carries its own meaning and does not establish a performance credit.
A fact dated after the query date is outside the historical graph view.

Search creates its FTS index from admitted rows in memory for each request.
After ranking it verifies that the eligible projection stayed current.
Withdrawal during ranking triggers one retry and sustained changes return an
empty result. Keep the live evidence authority outside SQLite catalogue
snapshots so restoring old graph rows cannot restore permission.

[Programme windows](../../src/vjstv/schemas/v1/audiovisual-programme-window.schema.json)
carry an official time, IANA timezone, edition identity and evidence. The
upcoming view accepts explicit performance or application windows. A deadline
can never become a performance time through a graph join. Cancelled or
conflicting current revisions suppress the edition for the selected window
kind. The live revision guard still applies after restoring an older export.
