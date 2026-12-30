# Canonical creative identities

The [v1 identity manifest](../../src/vjstv/schemas/v1/creative-identities.schema.json) assigns opaque IDs to people,
studios, collectives, and temporary teams. A separate practitioner ID can refer to a reviewed person within a time
window. Names, links, location, portfolio, disciplines, tools and studio claims carry stable claim IDs and exact
source evidence. Contact permissions and booking records belong to the separate private roster. Importer-provided
labels and URLs are candidate evidence until reviewed.

Name matching uses Unicode NFKC, case folding and whitespace normalization without changing display spelling.
Reviewed transliterations are explicit aliases. Accent folding and fuzzy comparison are review signals only.
Reviewed old names and profile URLs have half-open date ranges. HTTPS URL matching normalizes host and default
port while preserving the path. Query strings, credentials and fragments are outside the public profile link shape.
A changed slug can be captured as a new claim without changing the owner’s opaque source identifier.

`IdentityIndex.view(access, as_of=...)` applies the explicit entity and evidence policies before matching or counting.
Provide the view with the current authorization policy. `resolve` returns `resolved`, `review`, `ambiguous`,
`not_found` or `unavailable` and the admitted evidence behind each candidate. A unique reviewed source identifier
can resolve a mention only when the caller's `anchor_verified` callback verifies the exact incoming binding. A
public homepage, especially a shared studio URL, and an exact name create candidates for review. Scores rank
signals and have no probability interpretation. `duplicate_groups` reports exact-name and anchor collisions without
rewriting IDs. This is a bounded local-batch implementation and exposes stable IDs for the downstream catalogue index.

The [review journal](../../src/vjstv/schemas/v1/identity-review.schema.json) pins changes to the immutable snapshot
and expected generation. A merge requires a separately approved owner confirmation, source record, or corroborated
profile basis. An authorized split reverses a specified active merge. Original source identities and their claim IDs
remain stable, so splitting restores their original routing. The journal stores approval references outside public
profiles. Current reviewer and source authorization are rechecked when following a merge. A withdrawn merge
approval makes its redirect unavailable. Use a fresh view when the review generation changes. Splits remove old
redirects without reviving prior guesses. The review callback verifies human authority and the full approval packet.

For the roster, use `view.practitioner(id)` to retrieve the canonical entity and evidence when the practitioner is
eligible. For catalogue joins, keep the original ID on the edge and resolve through `view.canonical(id)` on read.
These APIs provide identity evidence. Representation, contact consent, roles on particular productions and current
availability have separate authority. [Identity issue #19](https://github.com/VJsTV/model/issues/19) · [Talent roster issue #58](https://github.com/VJsTV/model/issues/58)

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_creative_identity.py -v
```
