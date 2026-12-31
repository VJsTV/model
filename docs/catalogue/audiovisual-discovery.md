# Audiovisual discovery

The lexical baseline searches admitted names and aliases with SQLite FTS5. Hybrid search
recognizes controlled facet names and aliases, then finds verified relationships from a directly
credited production. The result explains which role the person had and how the production
relates to the requested feature. Taxonomy expansion follows up to three explicit
`narrower_than` edges. Venue and festival routes require both an admitted programme link
and a documented occurrence. Exact eligible IDs take precedence over lexical ranking.

Use `discover(catalog, Query(text), access, as_of=day, creative=production_view)` for the
Python interface. `Query` supports explicit feature IDs, an entity kind, a credit role, a
lower occurrence-date bound, and a result limit. Several recognized phrases rank entities
by the number of matched features and path length, with lexical rank resolving ties. A
result carries up to five evidence paths. The cited credit establishes participation
in that role on that production. Claims about who actually operated a specific tool
need their own evidence. A hybrid feature query can abstain if a credit, production,
assertion, or required intermediate entity is unavailable.

The temporary FTS5 index is built from authorized labels for each request. Hidden
labels contribute neither matches nor document frequencies. Use the same date and
current authority in the catalogue and creative views. The
[v1 search result](../../src/vjstv/schemas/v1/audiovisual-search-result.schema.json) includes
the catalogue revision, evidence revisions, and the number of labels actually indexed
for the query. Lexical-only searches with a role, feature ID, or date constraint abstain,
because those constraints require graph evidence.

## Offline evaluation

The fixture fixes the catalogue revision and clock. It compares the two modes on
18 cases, including exact IDs, same-name artists, Japanese aliases, domain vocabulary,
roles, dates, and abstention when evidence is private, withdrawn, merely reported, or
separated by a missing node. Lexical retrieval returns label matches.
The comparison uses small synthetic fixtures to verify behavior and does not qualify
production relevance or throughput.

| Metric | Lexical | Hybrid |
| --- | ---: | ---: |
| Recall@3 over 12 positive cases | 0.333 | 1.000 |
| nDCG@3 over 12 positive cases | 0.333 | 1.000 |
| Correct abstention over 6 cases | 6/6 | 6/6 |
| Citation coverage of returned results | 100% | 100% |
| Results citing disallowed evidence | 0 | 0 |

The report includes the catalogue and judgment digests, per-query results, and metrics
by query class. The synthetic import contains 44 nodes, 6 aliases and 38 stored links.
The authorized projection contains 41 nodes, 4 aliases and 45 links, including
currently eligible creative credits and affiliations. Up to 45 labels are indexed.
The report compares graph IDs against synthetic Jekyll search and sitemap inventories.
A production coverage comparison requires approved sanitized exports.

```sh
PYTHONPATH=src python -m evals.discovery.evaluate
PYTHONPATH=src python -m evals.discovery.evaluate --query "artists experienced in fulldome projection"
PYTHONPATH=src python -m evals.discovery.evaluate --query "interactive installations"
```

[Catalogue graph](audiovisual-graph.md) · [Discovery issue #40](https://github.com/VJsTV/model/issues/40)
