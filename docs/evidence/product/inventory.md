# VJs TV product inventory

Source checked on 2026-12-30 at website main commit
`33adaf75d7a64bd35b088840c5765b4d07af1e24`. The roadmap baseline was
`4c35d1ebb9d99fb776a5f238536c5a33202029f2`. Counts describe Git blobs, and
byte counts are logical blob sizes. [Current tree][tree] · [Drift comparison][drift]

## Repository and collections

| Inventory | Baseline | Current |
| --- | ---: | ---: |
| Tracked files | 5,356 | 5,359 |
| Logical bytes | 335,468,087 | 335,473,900 |
| Tracked `_site/` output | 2,361 | 2,361 |
| Assets under `assets/` | 2,235 | 2,235 |
| Attachments under `attached_assets/` | 191 | 191 |
| Media-directory files | 13 | 13 |

The new files are email and binding tests and a fake email-provider helper.
The deployment-relevant source changes in that range include Wrangler bindings,
email handling, the checkout webhook and CI. The tracked site output also has
package manifest changes. Exclude generated, binary, media, private and
historical audit content from model ingestion. Use rebuilds to establish
current generated output. [Drift comparison][drift] · [Jekyll exclusions][exclude]

| Jekyll collection | Tracked files | Output route | In search feed |
| --- | ---: | --- | --- |
| `vjs` | 27 | `/artists/:name` | Yes |
| `projects` | 83 | `/projects/:name` | Yes |
| `events` | 37 | `/events/:name` | Yes |
| `studios` | 60 | `/studios/:name` | Yes |
| `technology` | 39 | `/technology/:name` | Yes |
| `sponsors` | 1 marker, 0 records | `/sponsors/:name` | No |
| `loop_packs` | 1 | `/marketplace/:name` | No |

Jekyll builds collection pages into `_site` and generates collection-derived
hub pages through a Ruby plugin. Liquid renders the five search-feed collections
and includes all seven collection families in the sitemap, with video metadata
for applicable projects. [Collections][collections] · [Generator][generator] · [Search feed][search] · [Sitemap][sitemap]

GitHub tracker metadata at review time showed 3 open and 31 closed issues,
and 1 open and 44 closed PRs. Submission issue bodies were outside the review.

## Worker routes

The Worker dispatches API requests to shared handlers, applies middleware to
covered requests, and uses an asset binding for the site output. The methods
below combine the dispatch table and handler restrictions. The response and
side-effect categories describe the product handler. The model records source
observations through the offline snapshot contract. [Worker router][worker] · [Handlers][handlers] · [Form guard][guard]

| Path | Method | Product behavior |
| --- | --- | --- |
| `/api/health` | GET | Returns service health metadata |
| `/api/submit` | POST | Processes browser intake and may create a review issue |
| `/api/booking` | POST | Processes booking intake and may create a review issue and send email |
| `/api/partner` | POST | Processes partnership intake and may create a review issue |
| `/api/report` | POST | Processes a report and may create a review issue |
| `/api/analytics` | GET | Reads authorized analytics aggregates |
| `/api/analytics/charts` | GET | Reads authorized chart aggregates |
| `/api/subscribe` | POST | Records pending subscription state and may send confirmation email |
| `/api/subscribe/confirm` | GET | Changes subscription state and may send email |
| `/api/checkout/create-session` | OPTIONS, POST | Answers preflight or requests a payment-provider session |
| `/api/checkout/webhook` | POST | Processes a provider callback and can trigger fulfillment email |
| `/api/stream/status` | GET, OPTIONS | Reads scheduler heartbeat state or answers preflight |
| `/api/stream/heartbeat` | POST | Accepts authenticated scheduler telemetry and updates heartbeat state |

The four intake routes share form guards and moderation. The subscription
confirmation GET changes state. HTTP method alone therefore cannot authorize a
model action. Keep consent, moderation disputes and fulfillment decisions in the
product lanes. Use synthetic tests for duplicate and out-of-order provider
events, dependency outages and pending moderation. [Form guard][guard] · [Confirmation handler][confirmation] · [Webhook handler][webhook]

## Deployment and broadcast topology

| Layer | Source evidence | What remains to verify |
| --- | --- | --- |
| Static build | Jekyll, collection templates, exclusions and generated `_site` | Artifact digest for a specific release |
| Cloudflare Worker | Wrangler declares the Worker entry, asset directory, data bindings and an AI binding | Installed binding state and active serving revision |
| Pages-style configuration | Repository config names `_site` as its publish directory | Active configuration and public DNS mapping |
| Development and preview | Replit config starts an Express server with static output, health and a YouTube metadata route | Express preview and Worker behavior have different route coverage |
| CI | The pinned SHA has successful Security and quality, Pages build and deployment, and push workflow runs | Active serving SHA, rollout routing and playback remain unobserved |

A CI result establishes the workflow outcome for its head SHA. A serving
revision requires a matching deployment receipt from the product owner.
Playback requires independent observation for that channel, revision and time.
[Wrangler][wrangler] · [Pages-style config][pages-config] · [Preview config][preview] · [Express server][express] · [Quality run][ci] · [Pages run][pages] · [Push run][push]

The broadcast Compose source declares three FFmpeg channel processes for live
programming, loops and education. The scheduler reads signed schedules,
selects playlists, requests encoder restarts through a local broker and sends
heartbeat telemetry to the Worker. A repository sync service and an
administration service sit on the operations side of that boundary. The source
describes configured intent. Installed process versions, release provenance,
operator access and provider playback remain unobserved. [Compose][compose] · [Scheduler][scheduler] · [Restart broker][restart] · [Heartbeat reader][stream]

## Historical reconciliation

| Historical record | Last source change | Reconciliation scope |
| --- | --- | --- |
| `GROWTH_AUDIT.md` | 2026-05-02 | Discovery, content and growth hypotheses. Current search and collection behavior is pinned above |
| `WEBSITE_AUDIT_2026-08.md` | 2026-08-21 | Site structure, routes and deployment. Use the current source for route and configuration claims |
| `AUDIT.md` | 2026-08-24 | Engineering and review context. Use current source and CI for implementation and build claims |

Dates come from Git history of the files. Audit findings and private Drive
records require a reviewed, redacted handoff for claim-by-claim comparison.
Active DNS, serving releases, deployed bindings and broadcast observations
remain open under issue #6. [Growth history][growth-history] · [Website audit history][website-history] · [Audit history][audit-history] · [Issue #6][issue]

## Reproducible verification

Retrieve each pinned tree with the read-only GitHub API using
`gh api 'repos/VJsTV/website/git/trees/<commit>?recursive=1'`. Check that
`truncated` is false, count the `blob` entries and sum their `size` fields.
Compare blob SHAs by path across both trees. Group the current collection
entries by their first path segment and distinguish markers from records.
Read the current router and collection configuration from their pinned paths.
Use separate issue and PR filters for tracker counts and the GitHub Actions
`head_sha` filter for workflow results.

Run `PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_product.py`
for the offline decision cases. See the [product snapshot contract](snapshot.md).

[tree]: https://github.com/VJsTV/website/tree/33adaf75d7a64bd35b088840c5765b4d07af1e24
[drift]: https://github.com/VJsTV/website/compare/4c35d1ebb9d99fb776a5f238536c5a33202029f2...33adaf75d7a64bd35b088840c5765b4d07af1e24
[exclude]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/_config.yml#L67-L100
[collections]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/_config.yml#L41-L62
[generator]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/_plugins/programmatic_pages.rb
[search]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/search.json
[sitemap]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/sitemap.xml
[worker]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/worker/index.js
[handlers]: https://github.com/VJsTV/website/tree/33adaf75d7a64bd35b088840c5765b4d07af1e24/functions/api
[guard]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/functions/_lib/guard.js
[confirmation]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/functions/api/subscribe/confirm.js
[webhook]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/functions/api/checkout/webhook.js
[wrangler]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/wrangler.jsonc
[pages-config]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/cloudflare.toml
[preview]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/.replit
[express]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/api/server.js
[ci]: https://github.com/VJsTV/website/actions/runs/52753932027
[pages]: https://github.com/VJsTV/website/actions/runs/52753930615
[push]: https://github.com/VJsTV/website/actions/runs/52753931865
[compose]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/vjstv-docker/docker-compose.yml
[scheduler]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/vjstv-docker/scripts/scheduler.js
[restart]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/vjstv-docker/sidecar/restart-sidecar.js
[stream]: https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/functions/api/stream/status.js
[growth-history]: https://github.com/VJsTV/website/commit/089e54d31a1d7fa7814012c1a843f7f452a0604c
[website-history]: https://github.com/VJsTV/website/commit/2159c6f21ea2b3d70bc7434e7461fd2c8cc2af10
[audit-history]: https://github.com/VJsTV/website/commit/d05b746b1136059db01e0d2a7c83a6750c3d0762
[issue]: https://github.com/VJsTV/model/issues/6
