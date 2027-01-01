# Broadcast provider and protocol comparison

Retain the YouTube-oriented route as the baseline. Compare a managed HLS
alternative against the same source, viewer devices, network profiles,
eligibility windows and independent playback observer. Rehearse isolated
FFmpeg plus test CDN as a fallback, with separate owner approval before any
live use. Reserve WebRTC evaluation for workloads that need interaction.
This review makes no production changes. [Provider evaluation issue](https://github.com/VJsTV/model/issues/36)

The website review used the public source comparison on 2026-12-31. The head
was 15 commits ahead of the issue's source pin. The compare result listed no
changes to `live/index.html`, `vjstv-docker/docker-compose.yml`,
`_includes/utilities/video.html` or `functions/api/stream/status.js`.
The baseline describes source design and supplies no evidence about live
configuration or playback. [Pinned product inventory](../../evidence/product/inventory.md) · [Website revision comparison](https://github.com/VJsTV/website/compare/4c35d1ebb9d99fb776a5f238536c5a33202029f2...33adaf75d7a64bd35b088840c5765b4d07af1e24)

## Protocol and architecture model

| Protocol | Role in the proposed pipeline | Dependencies and evidence to collect |
| --- | --- | --- |
| SRT | Encoder-to-relay contribution or directly into a compatible managed input | Match caller/listener roles, UDP reachability, build support and recovery latency. Capture packet loss, encoder progress and ingest continuity. [FFmpeg protocol reference](https://github.com/FFmpeg/FFmpeg/blob/495a22d0d39be3281286bb70140f428dd352e010/doc/protocols.texi) |
| RTMPS | TLS-protected provider ingest from an encoder or relay | Match provider input and authorized credentials. Verify ingest separately from the player's decoded frames after reconnect. [FFmpeg protocol reference](https://github.com/FFmpeg/FFmpeg/blob/495a22d0d39be3281286bb70140f428dd352e010/doc/protocols.texi) |
| HLS | Adaptive HTTP delivery through an origin and CDN | Validate renditions, manifest/segment continuity, cache behavior, player startup and caption/language playback. [FFmpeg HLS muxer reference](https://github.com/FFmpeg/FFmpeg/blob/495a22d0d39be3281286bb70140f428dd352e010/doc/muxers.texi) |
| LL-HLS | Evaluate lower-delay HTTP delivery while retaining an adaptive player path | Verify packager, CDN and client interoperability for the provider's LL-HLS output. FFmpeg's documented DASH muxer `lhls` option emits an `EXT-X-PREFETCH` draft tag. Treat that path separately from a qualified provider LL-HLS path. [FFmpeg muxer reference](https://github.com/FFmpeg/FFmpeg/blob/495a22d0d39be3281286bb70140f428dd352e010/doc/muxers.texi) · [MediaPackage v2 manifest types](https://github.com/aws/aws-sdk-go-v2/blob/dabcc4e24717a8c090e1eec592b8bd892c35c0c3/service/mediapackagev2/types/types.go) |
| WebRTC | Browser playback or interactive flow with a separately scoped signaling and media path | Test connectivity, relay demand, reconnect, auth expiry, accessibility, supported clients and archive options. [W3C WebRTC specification source](https://github.com/w3c/webrtc-pc/blob/b129d62b2e1b24e7167d743e2a6eaaf0664a90e3/webrtc.html) |

## Provider capabilities and unknowns

The Cloud documentation hosts returned HTTP 403. The table uses public,
provider-maintained, revision-pinned references fetched on 2026-12-31 through
the authorized GitHub connection. SDK definitions establish documented
interface capabilities. Verify account entitlement, region and limits before
a pilot. No account or media service was contacted.

| Route | Capability established in cited source | Qualification outstanding |
| --- | --- | --- |
| YouTube Live | The discovery contract exposes an RTMPS ingest address and a live broadcast workflow. [Official YouTube API discovery document](https://github.com/googleapis/google-api-python-client/blob/e119682340948521b5ab61113279c93f254a990d/googleapiclient/discovery_cache/documents/youtube.v3.json) | Viewer transport selection, moderation and rights controls, current streaming limits, replay/retention, accessibility and operating cost. |
| Cloudflare Stream | Live inputs accept RTMPS or SRT. Automatic recording makes the input viewable via HLS/DASH and creates a replay. LL-HLS is documented as beta and requires automatic recording. Stream Live WebRTC is documented as GA, uses paired WHIP/WHEP and has no built-in recording. Established WHEP sessions can continue after token or key revocation. [Live input docs](https://github.com/cloudflare/cloudflare-docs/blob/a4608d876c804d303c9addf85f91ea62153e679d/src/content/docs/stream/stream-live/start-stream-live.mdx) · [WebRTC docs](https://github.com/cloudflare/cloudflare-docs/blob/a4608d876c804d303c9addf85f91ea62153e679d/src/content/docs/stream/webrtc.mdx) | For no-recording or immediate-withdrawal workloads, obtain an approved route that satisfies the rights terms. Verify caption and alternate audio behavior per protocol, replay export and deletion, support commitments and region constraints. |
| Mux Video | Official live stream types describe RTMP endpoints, SRT passphrases, HLS playback IDs, LL-HLS compatibility, embedded or generated subtitles, reconnect windows and new asset recording settings. [Live stream types](https://github.com/muxinc/mux-python/blob/5e7fac9e1fd6f9ac1f6fef6102382834f4e3f581/src/mux_python/types/video/live_stream.py) · [Creation options](https://github.com/muxinc/mux-python/blob/5e7fac9e1fd6f9ac1f6fef6102382834f4e3f581/src/mux_python/types/video/live_stream_create_params.py) | Confirm primary RTMPS requirements, account limits, a no-recording route where needed, pricing inputs, independent redundancy and recovery after disconnect. |
| AWS Elemental | MediaLive exposes RTMP Push/Pull and SRT Listener/Caller input types. MediaPackage v2 exposes HLS and LL-HLS manifest configuration. Treat encoder, packager, CDN and archive as separate cost and failure domains. [MediaLive input types](https://github.com/aws/aws-sdk-go-v2/blob/dabcc4e24717a8c090e1eec592b8bd892c35c0c3/service/medialive/types/enums.go) · [MediaPackage v2 types](https://github.com/aws/aws-sdk-go-v2/blob/dabcc4e24717a8c090e1eec592b8bd892c35c0c3/service/mediapackagev2/types/types.go) | Confirm region/account and selected input security, redundancy design, captions and archive path. Obtain region-specific rates for all services. |
| Isolated FFmpeg, origin and CDN | A compatible FFmpeg build exposes SRT and RTMPS transports and an HLS segmenter. The project would own the relay, rendition ladder, origin, storage, alerting and CDN configuration. [Protocol options](https://github.com/FFmpeg/FFmpeg/blob/495a22d0d39be3281286bb70140f428dd352e010/doc/protocols.texi) · [Muxer options](https://github.com/FFmpeg/FFmpeg/blob/495a22d0d39be3281286bb70140f428dd352e010/doc/muxers.texi) | Verify the actual build, packager and CDN contract, isolated backup and export, regional delivery, operational staffing and independent failover. |

## Workloads and dated cost assumptions

Run `python3.12 evals/broadcast/provider_scenarios.py` from the repository root.
The fixture models one two-hour event and three continuous channels over
30 days. Inputs are scenario assumptions. A source minute is channel
minutes summed across inputs. Viewer minutes multiply active minutes by
average concurrent viewers. Decimal GB is viewer minutes × 60 × average
delivery Mbit/s ÷ 8,000. The fixture moves 30 minutes of one channel's
demand to a standby in the failed-primary scenario while modeling an input
attempt on the primary. It preserves storage volume when replay expires
because retention and replay have separate grants.
[Scenario fixture](../../../evals/broadcast/provider-scenarios.v1.json)

The pinned Cloudflare public schedule quoted $0 for ingress and encoding,
$1 per 1,000 minutes delivered and $5 monthly per 1,000 minutes of reserved
storage capacity, rounded up to blocks in the model. The report excludes
account terms, taxes, extra requests from preloading, segment rounding,
relays, concurrent standby capacity, operator staffing, support, independent
backups and exit costs. Unknown charges remain null. A documented subtotal
covers only priced dimensions. Actual bills use measured billable minutes
and purchased capacity. The no-recording row shows storage sensitivity.
Standard Cloudflare RTMPS/SRT playback in the cited setup requires automatic
recording, so this row does not establish feasibility for that route.
[Cloudflare pricing source](https://github.com/cloudflare/cloudflare-docs/blob/a4608d876c804d303c9addf85f91ea62153e679d/src/content/docs/stream/pricing.mdx)

| Scenario | Viewer minutes | Cloudflare video subtotal in USD |
| --- | ---: | ---: |
| Two hours, 100 concurrent, 120 minutes retained | 12,000 | $17 |
| Two hours, 1,000 concurrent, 120 minutes retained | 120,000 | $125 |
| Two hours, 100 concurrent, zero retained capacity | 12,000 | $12 |
| Three continuous channels, 100 concurrent each, seven-day rolling retention | 12,960,000 | $13,115 |
| Three continuous channels, 100 concurrent each, 30-day retention | 12,960,000 | $13,610 |

At 1.2 Mbit/s the 100-viewer event models 108 GB versus 360 GB at 4 Mbit/s.
The minute-based subtotal is unchanged. For equivalent budgets on other
routes, collect input/encoding rates, license fees, CDN regional transfer
and request rates, storage/restore, relay capacity, support, operator time
and failover commitments. No prices are assumed for the other routes.

## Decision and handoff

For a pilot, run paired authorized replays across connectivity profiles with
one scenario manifest and a route-specific independent player. Record
eligible, available and unknown seconds, startup and glass-to-glass latency
as separate series, stalls, ingest and delivery faults, restoration times,
archive completeness and operator minutes. Score caption rendering,
moderation operations, source custody, rights withdrawal, account export and
exit portability. Use the same admission and retention terms across
candidates. [Independent monitoring issue](https://github.com/VJsTV/model/issues/35)

The illustrative gate in the fixture uses 95% minimum observation coverage
for both routes and a two-second p95 glass-to-glass improvement. It also
requires no regression in observed availability, p95 startup, p95 recovery
or operator minutes. Migration stays subject to rights and territory
approval, reviewed full costs, independently verified fallback and owner
approval. The fixture values exercise a decision rule. No provider
performance, production SLO or charge is inferred from them.

Position the model and website outside the media processing and broadcast-host
trust boundaries. A fallback needs an owner-approved asset and route, isolated
credentials, independently observed playable picture and continuity checks
against the desired revision. Expired replay rights suppress modeled replay.
An approved slate or stop remains the bounded recovery path when no eligible
content is available. [Broadcast host isolation](../isolation/README.md) · [Operations controls](../../security/broadcast/incidents.md)

## Simultaneous channel capacity and shared failures

`PYTHONPATH=src python3.12 -m evals.broadcast.concurrent_capacity --encoders`
replays explicitly hypothetical three-channel capacity, uplink and shared
failure domains. All three channels at the fixture contribution rate need
18 Mbit/s of ingest and 1,200 Mbit/s of viewer delivery capacity. A
30-minute loss shared by both routes leaves 5,400 channel-seconds unserved.
An independent three-channel standby with an assumed ten-second switch
leaves 30 channel-seconds unserved. A single-channel standby leaves 3,610.
At an assumed 12 Mbit/s primary uplink, one of three channels remains
unserved even without a failure. The simulations model service capacity.
Measured playable coverage still requires independent observation.

The managed route subtotal uses the cited, dated video rates and modeled
primary viewer minutes. For the self-hosted example, host and transfer
rates are explicitly hypothetical. Unpriced labor, archive, standby and
other terms keep the complete cost unknown. Both the shared and independent
managed examples have the same primary video subtotal. Their resilience
and unpriced standby costs differ.

The optional encoder benchmark ran on generated 640×360 H.264 frames at
25 fps input. A local run processed about 478 frames/s with one software
encoder and 949 frames/s aggregate with three. Reported per-process peak
RSS was about 45 MiB. The processes wrote to the null muxer. Network,
delivery, standby, provider latency, live recording and sustained load
remain outside that measurement.

Use independent contribution and delivery failure domains sized for all
channels when the operational requirement is whole-site recovery. A
single-channel reserve needs an explicit prioritization policy. Collect
paired provider observations, current pricing and rights approval before
recommending a migration. [Machine isolation](../isolation/README.md)
