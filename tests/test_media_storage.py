from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from vjstv.contracts import ContractError
from vjstv.media import MediaState, Rendition, RenditionRole
from vjstv.media_assets import AssetCatalogue, AssetKind, Integrity, ParentAsset, StorageClass
from vjstv.media_catalog import Catalogue
from vjstv.media_restore import AssetAuthority, MultipartManifest, RestoreEntry, RestoreManifest, open_restored, verify_or_restore
from vjstv.media_storage import CHUNK_BYTES, ApprovedBackupReader, IntegrityError, LocalObjectStore, ProviderVersion, copy_verified

FIXTURE = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 3, 10, tzinfo=timezone.utc)


def pin(payload):
    return Integrity(sha256(payload).hexdigest(),len(payload))


class StorageTests(unittest.TestCase):
    def setUp(self):
        fixture = json.loads((FIXTURE / "media-asset-scenario.v1.json").read_bytes())
        raw = json.loads((FIXTURE / "media-catalogue.v1.json").read_bytes())
        raw["recordings"][0].update(provider="OWNED",custody=True)
        self.catalogue = Catalogue.parse(raw)
        self.current = AssetCatalogue.parse(self.catalogue,fixture["manifest"])
        self.payloads = {key:value.encode() for key,value in fixture["payloads"].items()}
        self.original = self.current.assets["asset-original"]
        self.derived = self.current.assets["asset-full"]
        self.allow = True
        self.authority = AssetAuthority(lambda:self.current,lambda *_:self.allow)
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.temp = Path(root.name)
        self.backup = self.store("backup")
        self.stage = self.store("stage")
        self.manifest = RestoreManifest.capture("fixture-restore",(self.derived.asset_id,),self.current)

    def store(self, name):
        folder = self.temp / name
        folder.mkdir(mode=0o700)
        return LocalObjectStore(folder)

    def seed(self):
        for asset in (self.original,self.derived):
            self.backup.put(asset.object,BytesIO(self.payloads[asset.asset_id]))

    @staticmethod
    def object_path(store, ref):
        return store.root / ref.scope.partition / ref.storage_class.value / ref.integrity.sha256[:2] / ref.integrity.sha256

    def test_asset_metadata_roundtrip_and_lineage_errors(self):
        reloaded = AssetCatalogue.parse(self.catalogue,json.loads(json.dumps(self.current.to_wire())))
        self.assertEqual(self.derived.digest,reloaded.assets[self.derived.asset_id].digest)
        self.assertEqual(len(self.manifest.entries),2)
        self.assertEqual(RestoreManifest.parse(self.manifest.to_wire()),self.manifest)
        for transform in (replace(self.derived.transformation,parents=(ParentAsset("missing","a"*64),)),
                          replace(self.derived.transformation,parents=(ParentAsset(self.original.asset_id,"b"*64),))):
            with self.assertRaisesRegex(ContractError,"parent"):
                AssetCatalogue(self.catalogue,(self.original,replace(self.derived,transformation=transform)))
        cycle = replace(self.derived.transformation,parents=(ParentAsset(self.derived.asset_id,self.derived.object.integrity.sha256),))
        with self.assertRaisesRegex(ContractError,"cycle"):
            AssetCatalogue(self.catalogue,(self.original,replace(self.derived,transformation=cycle)))
        scope = replace(self.derived.object.scope,grant_revision="other")
        with self.assertRaisesRegex(ContractError,"scope"):
            AssetCatalogue(self.catalogue,(self.original,replace(self.derived,object=replace(self.derived.object,scope=scope))))

    def test_sidecars_and_preservation_package_types_restore_as_distinct_assets(self):
        rows = (self.original,self.derived)
        renditions = self.catalogue.renditions
        for kind,role in ((AssetKind.IMAGE,RenditionRole.POSTER),(AssetKind.VIDEO,RenditionRole.PREVIEW),
                          (AssetKind.AUDIO,RenditionRole.AUDIO),(AssetKind.CAPTIONS,RenditionRole.CAPTIONS),
                          (AssetKind.TRANSCRIPT,RenditionRole.TRANSCRIPT),(AssetKind.PROJECT,None),
                          (AssetKind.LICENSE,None),(AssetKind.PACK,None)):
            label = f"fixture-{kind.value}"
            payload = f"Synthetic {kind.value} byte fixture, not a media file.".encode()
            item = replace(self.derived,asset_id=label,kind=kind,format=None,
                           object=replace(self.derived.object,integrity=pin(payload),storage_class=StorageClass.PRESERVATION))
            rows += (item,)
            if role is not None:
                renditions += (Rendition(label,"full-1",label,role),)
            self.backup.put(item.object,BytesIO(payload))
        self.seed()
        self.current = AssetCatalogue(replace(self.catalogue,renditions=renditions),rows)
        manifest = RestoreManifest.capture("fixture-all-kinds",tuple(item.asset_id for item in rows[1:]),self.current)
        receipt = verify_or_restore(manifest,self.backup,self.authority,stage=self.stage)
        self.assertEqual((receipt.status,receipt.verified_count,receipt.staged_count),("staged",10,10))

    def test_scope_isolation_and_atomic_duplicate_put(self):
        body = self.payloads[self.original.asset_id]
        ref = self.original.object
        with ThreadPoolExecutor(max_workers=2) as pool:
            tuple(pool.map(lambda _:self.backup.put(ref,BytesIO(body)),range(2)))
        different = replace(ref,scope=replace(ref.scope,grant_id="unrelated-grant"))
        with self.assertRaises(FileNotFoundError):
            self.backup.open(different)
        self.backup.put(different,BytesIO(body))
        self.assertNotEqual(self.object_path(self.backup,ref),self.object_path(self.backup,different))
        self.object_path(self.backup,ref).write_bytes(b"corrupt")
        with self.assertRaises(IntegrityError):
            self.backup.put(ref,BytesIO(body))
        with self.backup.open(different) as stream:
            copy_verified(stream,ref.integrity)

    def test_corrupt_bytes_leave_no_committed_object_and_reads_reject_links(self):
        ref = self.original.object
        with self.assertRaises(IntegrityError):
            self.backup.put(ref,BytesIO(b"corrupt"))
        with self.assertRaises(FileNotFoundError):
            self.backup.open(ref)
        path = self.object_path(self.backup,ref)
        outside = self.temp / "synthetic-outside"
        outside.write_bytes(b"synthetic metadata")
        path.symlink_to(outside)
        with self.assertRaises(OSError):
            self.backup.open(ref)
        self.assertEqual(outside.read_bytes(),b"synthetic metadata")

    def test_provider_read_is_version_pinned_and_expiration_checked(self):
        ref = self.original.object
        locator = ProviderVersion("fixture-approved","opaque-object","version-1",NOW + timedelta(seconds=1))
        opener = Mock(side_effect=lambda _:BytesIO(self.payloads[self.original.asset_id]))
        now = NOW
        adapter = ApprovedBackupReader({ref:locator},allowed=lambda obj,version: obj == ref and version == locator,
                                       open_version=opener,now=lambda:now)
        with adapter.open(ref) as stream:
            copy_verified(stream,ref.integrity)
        opener.assert_called_once_with(locator)
        now = locator.expires_at
        with self.assertRaisesRegex(PermissionError,"expired"):
            adapter.open(ref)
        opener.assert_called_once_with(locator)

    def test_verified_restore_and_current_access_rechecked_after_stage(self):
        self.seed()
        verification = verify_or_restore(self.manifest,self.backup,self.authority,observed_at=NOW)
        repaired = verify_or_restore(self.manifest,self.backup,self.authority,stage=self.stage,observed_at=NOW)
        self.assertEqual((verification.status,repaired.status,repaired.staged_count),("verified","staged",2))
        self.assertEqual(repaired.to_wire()["observed_at"],NOW.isoformat())
        with open_restored(self.manifest,repaired,self.stage,self.authority,self.derived.asset_id) as output:
            self.assertEqual(output.read(),self.payloads[self.derived.asset_id])
        self.allow = False
        with self.assertRaises(PermissionError):
            open_restored(self.manifest,repaired,self.stage,self.authority,self.derived.asset_id)
        self.allow = True
        self.object_path(self.stage,self.derived.object).write_bytes(b"bit rot fixture")
        with self.assertRaises(IntegrityError):
            open_restored(self.manifest,repaired,self.stage,self.authority,self.derived.asset_id)

    def test_missing_corrupt_or_interrupted_backup_never_yields_read_receipt(self):
        missing = verify_or_restore(self.manifest,self.backup,self.authority,stage=self.stage)
        self.assertEqual((missing.status,missing.reason,missing.staged_count),("failed","object_missing",0))
        self.seed()
        path = self.object_path(self.backup,self.original.object)
        path.write_bytes(b"corrupt")
        corrupt = verify_or_restore(self.manifest,self.backup,self.authority,stage=self.stage)
        self.assertEqual((corrupt.status,corrupt.reason,corrupt.staged_count),("failed","checksum_or_size_mismatch",0))
        path.write_bytes(self.payloads[self.original.asset_id])
        original_put = self.stage.put

        def interrupted(ref, stream):
            if ref == self.original.object:
                raise InterruptedError("fixture stage interruption")
            original_put(ref,stream)

        self.stage.put = interrupted
        failed = verify_or_restore(self.manifest,self.backup,self.authority,stage=self.stage)
        self.assertEqual((failed.status,failed.reason,failed.staged_count),("failed","storage_unavailable",1))
        with self.assertRaises(PermissionError):
            open_restored(self.manifest,failed,self.stage,self.authority,self.derived.asset_id)
        self.stage.put = original_put
        self.assertEqual(verify_or_restore(self.manifest,self.backup,self.authority,stage=self.stage).status,"staged")

    def test_tombstones_and_legal_hold_survive_historical_restore(self):
        deleted = replace(self.original,state=MediaState.DELETED)
        self.assertFalse(deleted.eligible_for_purge(NOW))
        self.assertTrue(replace(deleted,legal_hold=False).eligible_for_purge(NOW))
        self.assertFalse(replace(deleted,legal_hold=False).eligible_for_purge(NOW-timedelta(days=20)))
        self.current = AssetCatalogue(self.catalogue,(deleted,self.derived))
        source = Mock()
        denied = verify_or_restore(self.manifest,source,self.authority,stage=self.stage)
        self.assertEqual(denied.reason,"authorization_denied")
        source.open.assert_not_called()

    def test_restore_withdrawal_during_copy_and_missing_lineage(self):
        incomplete = RestoreManifest("missing-parent",(RestoreEntry(self.derived.asset_id,self.derived.digest),))
        self.assertEqual(verify_or_restore(incomplete,self.backup,self.authority).reason,"invalid_lineage")
        def withdrawn(_):
            self.allow = False
            return BytesIO(self.payloads[self.derived.asset_id])

        source = Mock()
        source.open.side_effect = withdrawn
        result = verify_or_restore(self.manifest,source,self.authority,stage=self.stage)
        self.assertEqual((result.reason,result.staged_count),("authorization_denied",0))

    def test_read_budget_and_quarantined_ancestor(self):
        reader = Mock()
        report = verify_or_restore(self.manifest,reader,self.authority,max_staging_bytes=1)
        self.assertEqual(report.reason,"restore_byte_budget")
        reader.open.assert_not_called()
        quarantine = replace(self.original,object=replace(self.original.object,storage_class=StorageClass.QUARANTINE))
        self.current = AssetCatalogue(self.catalogue,(quarantine,self.derived))
        revised = RestoreManifest.capture("quarantine",(self.derived.asset_id,),self.current)
        for asset in (quarantine,self.derived):
            self.backup.put(asset.object,BytesIO(self.payloads[asset.asset_id]))
        staged = verify_or_restore(revised,self.backup,self.authority,stage=self.stage)
        self.assertEqual(staged.status,"staged")
        with self.assertRaisesRegex(PermissionError,"quarantined lineage"):
            open_restored(revised,staged,self.stage,self.authority,self.derived.asset_id)

    def test_integrity_stream_has_bounded_reads(self):
        class BoundedBytes(BytesIO):
            def read(self, size):
                if not 0 < size <= CHUNK_BYTES:
                    raise AssertionError("overlarge integrity read")
                return super().read(size)

        payload = b"x" * (2 * CHUNK_BYTES + 5)
        copy_verified(BoundedBytes(payload),pin(payload))
        with self.assertRaises(IntegrityError):
            copy_verified(BoundedBytes(payload+b"x"),pin(payload))

    def test_multipart_resumes_and_checks_parts_and_whole_object(self):
        parts = self.store("parts")
        data = self.payloads[self.derived.asset_id]
        left,right = data[:10],data[10:]
        manifest = MultipartManifest("fixture-upload",RestoreEntry(self.derived.asset_id,self.derived.digest),(pin(left),pin(right)))
        manifest.stage_part(0,BytesIO(left),parts,self.authority)
        loaded = MultipartManifest.parse(manifest.to_wire())
        resumed = LocalObjectStore(parts.root)
        self.assertEqual(loaded.missing_parts(resumed,self.authority),(1,))
        with self.assertRaises(IntegrityError):
            loaded.stage_part(1,BytesIO(b"wrong part"),resumed,self.authority)
        loaded.stage_part(1,BytesIO(right),resumed,self.authority)
        with self.assertRaises(IntegrityError):
            replace(loaded,parts=tuple(reversed(loaded.parts))).finish(resumed,self.stage,self.authority)
        loaded.finish(resumed,self.stage,self.authority)
        with self.stage.open(self.derived.object) as stream:
            self.assertEqual(stream.read(),data)
        corrupt = replace(self.derived.object,storage_class=StorageClass.QUARANTINE,integrity=pin(left))
        self.object_path(parts,corrupt).write_bytes(b"corrupt staged part")
        with self.assertRaises(IntegrityError):
            loaded.finish(resumed,self.stage,self.authority)
