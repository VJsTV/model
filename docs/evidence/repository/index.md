# Repository source index

The index stores a reviewed offline source selection under its repository and full commit SHA.
The [v1 manifest](../../../src/vjstv/schemas/v1/repository-manifest.schema.json) lists paths, byte lengths,
SHA-256 digests of the original bytes and Git entry modes. The operator supplies a commit-pinned blob reader
and independently maintained callbacks for the current reviewed revision and per-path authorization.
Use a dedicated private SQLite database outside the Git checkout. Keep private data outside the selection.
The local index stores admitted excerpts from every retained revision. Treat backups as source material and
apply the source owner’s storage and deletion policy.

1. Parse the manifest with `RepositorySnapshot.parse` and open `RepositoryIndex` for its repository.
2. Call `ingest(snapshot, read)` with an offline reader bound to the reviewed revision. Classification skips
   generated, private, audit, unsupported, binary-extension, oversized and non-regular entries before the
   reader can open them. For selected entries, verify the expected byte length and digest and admit UTF-8 text.
3. Query `find` by literal phrase, path, exact symbol, blob digest or a path with an inclusive line interval. Use `graph` and `impact` to inspect static ownership
   and dependencies. `cite` resolves an evidence ID to its exact excerpt and
   [v1 citation](../../../src/vjstv/schemas/v1/repository-citation.schema.json).
   `lookup` returns the existing evidence contract for the memory and retrieval lanes.

An identical manifest replays without writes. A changed manifest for the same commit is rejected.
All rows for a new snapshot commit together. New commits reuse FTS postings for unchanged blobs of the
same language. Current reads use the caller’s live head and its path grants. A rename or deletion gives
old evidence IDs no match at the current commit. An explicit historical revision can retrieve earlier
citations, subject to current grants. Graph results include only currently admitted endpoints and evidence.
The index persists exact raw line slices, including CRLF. Each citation identifies the repository, revision,
path, symbol, inclusive line range and original blob digest.

| Source | Indexed structure |
| --- | --- |
| Python | AST classes, functions, qualified nested symbols and repository-local imports |
| JavaScript | Named functions and declarations, explicit named imports, literal route maps, static Cloudflare Pages handlers, calls to imported `guard*`/`require*` functions, and literal requests in test paths |
| Ruby | Declaration anchors and literal `require_relative` imports |
| YAML and JSON | Simple YAML block mapping keys and top-level JSON keys. Ambiguous or malformed inputs stay searchable as text |
| Liquid and HTML | Static includes, layouts, Jekyll collections and supported front matter |
| Markdown and text | Searchable documentation and supported front-matter keys |
| CODEOWNERS | Supported GitHub patterns with last-match precedence and exact rule citations |

The static graph records literal source relationships. Dynamic routing, metaprogramming, complex YAML, dynamic
Liquid tags and complete JS/Ruby parsing need dedicated parsers. Missing or ambiguous targets produce no resolved
edge. Test imports and literal requests indicate related tests. Executed tests and deployed behavior need separate
evidence. Head and grant callbacks are trusted local inputs, and the index keeps no credentials.

Run `PYTHONPATH=src python -m unittest discover -s tests -p test_repository_index.py -v` to replay the synthetic
website selection across two commits. The fixtures cover all supported languages, identical replay, conflicting
manifests, rename and deletion, an outdated README, duplicate slugs, malformed input, generated and oversized
files, transaction interruption, current authorization and historical citations. The real website inventory remains
available for the owner’s approval and later offline import. [Product inventory](../product/inventory.md)

## Frontend, runtime and call relationships

A graph edge has a versioned wire form with its endpoints and original
repository citation. Traverse browser pages to their literal scripts and
stylesheets, API requests to route declarations, and route handlers to
resolved named calls. Static form methods and default GET fetches are
recognized. The Worker parser supports bounded multiline named imports
and explicit method or default dispatch tables. An `ANY` edge captures
a fallback dispatcher entry. The handler retains authority over accepted
methods. At the pinned website source revision, the parser recovered 13
distinct Worker route paths and 15 dispatch entries. [Worker source](https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/worker/index.js)

Rust source supplies top-level function spans and simple local module
dependencies. Python AST calls resolve unambiguous local functions and
explicit named imports. JavaScript links literal named calls where bindings
are known. Ruby includes declaration and relative-require anchors. CSS
links literal stylesheet imports and remains searchable as text. TOML and
JSONC provide source anchors for literal entrypoints and build outputs.
Jekyll destination, Wrangler assets and Pages output directories refer to
logical output nodes. A graph output node records configured intent.
Deployment and playback still require their independent observations.
[Graph edge schema](../../../src/vjstv/schemas/v1/repository-edge.schema.json) · [Product snapshot](../product/snapshot.md)

The manifest still requires current owner admission before opening a file.
The source classifier can now admit CSS and JavaScript within a reviewed
`assets/` selection. Generated, binary and sensitive paths stay excluded.
Re-ingest the same immutable manifest with its checked blob reader to refresh
an existing index. The analysis version keeps already issued citations
resolvable, adds parsed anchors transactionally and preserves no-write
replay after the refresh. Historical queries can still find the citations
present when that snapshot was last indexed.

The impact planner follows the new edges back to affected frontend files and
runtime configuration. Static analysis leaves dynamic routes, package and
framework resolution, full language semantics and deployed state unresolved.
Use the synthetic regression to inspect bindings, malformed or ambiguous
inputs, source withdrawal, existing-index refresh and planned checks.

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_engineering_source_graph.py -v
```
