# Canonical audiovisual catalogue

The [v1 catalogue schema](../../src/vjstv/schemas/v1/media-catalogue.schema.json) covers a work, its performances,
recordings, edited editions, delivery renditions and recording-time segments. `Catalogue` verifies links across
one bounded in-memory import. An edition can derive from an earlier edition of the same recording. Renditions
reference private logical asset IDs. Provider playback references use a separate registry keyed by provider and
external ID. The same edition can have several provider references. A provider ID conveys no custody or rights.

Creator and production references use opaque IDs, roles and revisioned evidence. The website adapter captures a
project name, artist display label, Vimeo identifier and HTTPS playback URL as review candidates. The caller must
resolve artist identity and approve evidence and grants before attaching claims. A query-string or credential-bearing
URL is rejected. The adapter does not download the referenced object. [Product source inventory](../evidence/product/inventory.md)

Unknown values are nullable. Dates retain year, month or day precision. Video tracks can carry dimensions, codec,
color metadata, pixel aspect and a rational nominal frame rate. Variable frame rate does not establish exact
frame boundaries. Audio `null` means unknown. An empty array records that the source has no audio tracks.
Structural validation checks compatible known metadata and conflicting duplicate inputs. An evidence reference
records where a claim came from. It does not certify that media was inspected.

Segments are half-open millisecond intervals in the recording timeline. Their end cannot exceed a known recording
duration. Tombstones preserve historical identities and hide descendants from live playback lookup. A caller must
check current grant and evidence on every public lookup. Existing `media.validate_links` callers can continue using
only works, performances, recordings and segments. The canonical manifest adds independent edition and rendition
entities without migrating those callers.

```sh
PYTHONPATH=src python -m unittest discover -s tests -p 'test_media*.py' -v
```

The fixture contains two recordings, two edits of one recording, two provider references for one edition, unknown
audio, precise variable-frame-rate metadata and a source-bounded segment. No audiovisual files are in the fixture.
[Canonical media issue #18](https://github.com/VJsTV/model/issues/18)
