# Bidirectional project and talent matching

Use `Matcher.match_projects` for one represented artist across reviewed
projects and `Matcher.shortlist_artists` for one scoped client role.
A project recommendation matches a specific role. A whole team requires
the separate aggregate feasibility check. Both operations use the same
current authority and eligibility checks before ranking.

The host binds the authenticated tenant and principal, the exact project
and artist revisions, and the trusted pair review. The review must admit
mandate, opportunity, availability, geographic and travel feasibility,
conflict, usage rights, preferences and commercial terms. The matcher
checks the required verified role and skill claims, privately compares
the same-currency fee, travel and other cost allowance to the project
budget, and checks known shared-resource quantities. Unknown, stale,
or unsupported hard facts yield review. Explicit prohibitions remain
denied. Unauthorized candidates produce no trace or recommendation.

## Feature and model boundary

- Structured rules use verified preferred skills, evidence-backed style
  overlaps and artist project preferences. Only verified role and skill
  claims meet hard technical requirements.
- Lexical mode adds normalized word overlap over independently reviewed
  presentation summaries. Local embedding mode adds an optional pinned
  cosine signal through the existing local text embedding contract.
  Its adapter admits the exact model and public text provenance before
  each local encoding and verifies current admission before return.
  An unavailable signal carries no similarity credit. Only the
  structured score remains in that case.
- Both directions use deterministic ordering and a diversity pass that
  prefers up to two results per group before filling remaining slots.
  Project results group by project kind. Artist results group by the
  trusted creator grouping. Every reason carries its rule or model
  revision and admitted evidence references.
- The API accepts no advertiser spend or popularity inputs. Fees and
  currencies inform hard feasibility. They are kept out of the returned
  shortlist. Neither the ranking nor its trace creates a proposal,
  license, booking or commercial commitment.

Use the current agency SHORTLIST context to bind project and creator
access. The optional adapters take reviewed briefs, direct credited
portfolio segments, scoped talent-card features, and the calendar's
coarse read-only availability decision. Opportunity freshness and
current rights must remain part of the trusted host review. Owner-run
integration uses pinned branches until these interfaces are merged.

[Matching issue #60](https://github.com/VJsTV/model/issues/60) · [Agency authority #115](https://github.com/VJsTV/model/pull/115) · [Briefs #122](https://github.com/VJsTV/model/pull/122) · [Opportunity watchlist #123](https://github.com/VJsTV/model/pull/123) · [Roster #124](https://github.com/VJsTV/model/pull/124) · [Calendar #125](https://github.com/VJsTV/model/pull/125) · [Local retrieval #109](https://github.com/VJsTV/model/pull/109)

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_agency_matching.py -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

[Matching results schema](../../src/vjstv/schemas/v1/agency-matching-results.schema.json) · [Frozen synthetic judgments](../../evals/agency/matching-cases.v1.json)
