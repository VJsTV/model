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
