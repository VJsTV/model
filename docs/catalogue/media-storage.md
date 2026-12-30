# Private media assets and restoration

The [v1 asset manifest](../../src/vjstv/schemas/v1/media-asset-manifest.schema.json) attaches a physical object to a
canonical recording. Originals, quarantine, working copies, delivery copies and preservation packages have distinct
storage classes. The asset kind covers video, audio, images, captions, transcripts, project files, licenses and packs.
Each physical object has an exact byte count and SHA-256. A derived asset pins its parents’ IDs and hashes, the recipe
revision and digest, tool version and evidence. `AssetCatalogue` validates the graph, cross-checks rendition metadata,
and makes a tombstoned parent’s descendants unavailable. One graph is a bounded batch with its complete parent
closure. At library scale, keep the index outside Git and partition imports by permission domain and recording.
[Canonical catalogue](media-catalogue.md)

## Storage and access

`LocalObjectStore` streams one MiB at a time into private temporary objects. A successful hash and length check
precedes atomic publication of each content address. The directory layout partitions objects by permission domain,
grant ID and revision, visibility, encryption class, storage class and digest prefix. Identical bytes under different
grants stay separate. The implementation uses owner-only POSIX directories and verifies existing content instead
of overwriting it. Set the store’s root outside the repository. Encryption classification records the operator’s
storage posture. Provision and verify encryption using the host or provider’s separate controls.

`BackupReader` and `ObjectStore` define the operator adapter contracts. `ApprovedBackupReader` uses a caller-owned
read-only connector and an explicit registry of exact private versions. It checks expiry and live authorization
before invoking that connector. The repository ships a local implementation. A service owner must map approved
provider bucket versions and permissions before enabling any provider integration.

| Storage option | Intended role and remaining checks |
| --- | --- |
| Local encrypted filesystem | Private working copy and staging. Check disk reservation, durable backups and host-specific filesystem behavior |
| R2 or equivalent object store | Delivery replication or private objects with owner-managed binding, version custody and current grants |
| S3-compatible backup | Version-pinned backup separate from delivery authority. Verify configured version retention, encryption and restore behavior |
| Managed streaming or external video | Playback references. Verify provider/account rights independently and keep original custody separate |

Retention and legal hold affect purge eligibility. Tombstoning preserves lineage and prevents active retrieval.
`eligible_for_purge` reports eligibility after a recorded retention deadline and without a legal hold. Destructive
selection and execution belong to the owner. The implementation provides no automatic purge action.

## Multipart and restore workflow

1. Pin an ordered [multipart manifest](../../src/vjstv/schemas/v1/media-multipart-manifest.schema.json) of byte lengths
   and hashes. Use a dedicated quarantine part store with the same permission scope. Reopen the store and call
   `missing_parts` to resume. Each part is checked on staging and assembly. Completion checks the whole object.
2. Capture a [restore manifest](../../src/vjstv/schemas/v1/media-restore-manifest.schema.json) for the chosen assets and
   their transitive parent pins. Its entries identify exact asset metadata digests. Keep the approved manifest and
   trust records separate from backup payloads. Supply current catalogue and grant checks through `AssetAuthority`.
   Map its preservation purposes to the owner-approved current `preserve` authorization, and gate restored reads on
   the separate current use and evidence authorization. A provider expiry or withdrawn grant blocks backup access.
3. Run `verify_or_restore` with a read-only backup and optionally a private destination stage. Checksums cover the
   exact manifest and byte counts. All backups are verified before the first destination write. Each object commits
   atomically. An interrupted batch may leave private staged objects. Only a trusted success
   [receipt](../../src/vjstv/schemas/v1/media-restore-receipt.schema.json) authorizes the restored-read entry point.
   Use the dated receipt with the exact archived manifest for checksum history.
4. `open_restored` rechecks the live catalogue, current grants and object bytes before returning a verified local
   stream. The operator’s delivery gateway owns any later transfer or cache policy. Restore creates no publication,
   provider permissions or catalogue updates. Apply current deny rules after a backup or ledger restore.

Use an operator-selected staging byte ceiling and reserve disk space. Restoring to a destination can temporarily
require the verified private stage and a second copy in the object store. Bytes are streamed even for large objects.
Cross-provider publication, durable backup scheduling, replication monitoring and live provider qualification remain
owner integration tasks.

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_media_storage.py -v
```

The fixture suite uses short generated byte strings. It verifies concurrent duplicate writes, permission separation,
content corruption, missing parents, expired provider access, multipart interruption, tombstones, legal hold and
failed then retried restoration. [Storage issue #24](https://github.com/VJsTV/model/issues/24)
