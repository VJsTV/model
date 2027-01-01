# Signed, rights-aware playlist acceptance

A channel has one accepted desired playlist at a time. Proposed playlists use
immutable, half-open UTC intervals. Use `wall_time` with an IANA zone when
converting local programming. Supply a fold for repeated local times and
resolve nonexistent wall times before staging.

Base programming uses priority zero. Higher-priority programmes are event
overrides. Overlapping programmes of equal priority are rejected. The compiler
chooses the highest priority deterministically, rejoins interrupted base
programming at the correct instant, and preserves gaps. Each effective slot
identifies the exact playlist digest, programme and half-open interval.

Playlist acceptance uses a compare-and-swap revision per channel. The signed
release manifest must name the same channel, revision, playlist digest, grant
revision and validity window. Signature verification uses the existing
external verifier contract. The caller also supplies current owner approval
for the exact manifest. The programme rights adapter verifies the immutable
asset against its approved rendition and checks the broadcast grant over
the remaining programme interval, including fallback. A denied or invalid
candidate leaves the accepted playlist untouched. A rollback is a newly
signed higher revision with an explicit reference to accepted channel history.

Accepted programming describes desired state. The independent host release
gate still owns installation and activation. Apply receipts and playback
observations use the separate revision-bound scheduler contracts. The tests
use synthetic grants and verification callbacks.

[Playlist schema](../../src/vjstv/schemas/v1/broadcast-playlist.schema.json) · [Control-plane issue #33](https://github.com/VJsTV/model/issues/33)

An exact retry after an interrupted response returns the existing desired
revision when the manifest and playlist both match the current head. Signature,
current approval and remaining programme rights still apply. A conflicting
manifest or stale revision cannot overwrite the channel.

A signed rollback pins the last approved immutable playlist artifact selected
by the release gate. The schedule ledger separately validates a new
higher-revision wrapper containing the same remaining programme, asset
bindings, territories and fallback, clipped to the newly signed time window.
The new grant revision must authorize the remaining programming. The new
wrapper digest fences pending operations while the signed artifact digest
retains the independent deployment identity.
