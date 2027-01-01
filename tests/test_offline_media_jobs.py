from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import test_offline_media_worker as worker_fixtures
from vjstv.contracts import ContractError, Decision, EvidenceRef, Visibility
from vjstv.ingestion import PURPOSE, ROUTE, Pipeline, Request
from vjstv.ingestion.queue import JobQueue, State
from vjstv.media import MediaFormat
from vjstv.media_assets import AccessScope, Asset, AssetKind, Integrity, ObjectRef, StorageClass
from vjstv.media_storage import LocalObjectStore
from vjstv.processing import Container, Processor, Recipe, Result, plan
from vjstv.processing.worker import Limits, ProcessingError, Worker, check_stop
from vjstv.rights import (
    ConsentAction,
    ConsentEvent,
    RenditionRights,
    Rightsholder,
    RightsAction,
    RightsLayer,
    RightsScope,
    RightsTerm,
    RightsUse,
)
from vjstv.rights_policy import RightsEngine, RightsPolicy


DAY = datetime(2026, 1, 1, tzinfo=timezone.utc)
REF = EvidenceRef("fixture-review", "v1", "fixture:review", Visibility.PRIVATE, True)
SOURCE = b"synthetic object represented by a fake worker"
OUTPUT = b"fixture derivative represented by a fake worker"


class FixtureWorker:
    def __init__(self):
        self.worker = SimpleNamespace(limits=Limits())
        self.before_verify = lambda: None
        self.fail = False
        self.source_codec = None
        self.probes = 0

    def probe(self, staged, expected, container, stop):
        self.probes += 1
        check_stop(stop)
        assert staged.read() == SOURCE
        source = worker_fixtures.PlanningTests().observation()
        if self.source_codec is not None:
            source = replace(
                source, streams=(replace(source.video[0], codec=self.source_codec), *source.audio)
            )
        return replace(source, asset=expected, container=container)

    def render(self, staged, output, observed, container, recipe, stop, *, on_verify):
        output.write(OUTPUT)
        self.before_verify()
        check_stop(stop)
        on_verify()
        if self.fail:
            raise ProcessingError("output_color_or_rate_mismatch")
        output.seek(0)
        derivative = replace(observed, asset=Integrity(sha256(OUTPUT).hexdigest(), len(OUTPUT)))
        return Result(plan(observed, recipe), observed, derivative, "1" * 64, "fixture", "2" * 64)


class JobFixture(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        object_root = self.root / "objects"
        object_root.mkdir(mode=0o700)
        queue_root = self.root / "jobs"
        queue_root.mkdir(mode=0o700)
        self.queue = JobQueue(queue_root, retries=1)
        self.addCleanup(self.queue.close)
        self.store = LocalObjectStore(object_root)
        self.worker = FixtureWorker()
        self.clock = DAY
        self.holder = Rightsholder(RightsLayer.CREATOR, "fixture-artist")
        scope = RightsScope(
            "fixture-studio",
            "edition-1",
            "rendition-1",
            "rendition-r1",
            ROUTE,
            RightsAction.ANALYZE,
            PURPOSE,
        )
        self.analysis = RightsUse(scope, "US", "grant-r1")
        self.edit = replace(self.analysis, scope=replace(scope, action=RightsAction.EDIT))
        self.terms = tuple(
            RightsTerm(
                self.holder,
                use.scope,
                "agreement",
                use.agreement_revision,
                Decision.ALLOW,
                frozenset({"US"}),
                DAY - timedelta(days=1),
                DAY + timedelta(days=1),
                (REF,),
            )
            for use in (self.analysis, self.edit)
        )
        self.profile = RenditionRights(
            *scope.rendition,
            (self.holder,),
            frozenset(set(RightsLayer) - {RightsLayer.CREATOR}),
            (REF,),
        )
        self.policy = RightsPolicy(1, "grant-r1", (self.profile,), self.terms)
        self.scanning = True
        self.scans = 0
        self.binding = True
        self.engine = RightsEngine(
            lambda: self.policy,
            lambda: self.policy.head,
            admit_evidence=lambda *_: True,
            verify_consent_review=lambda _: False,
        )
        self.pipeline = self.new_pipeline(self.worker)
        self.request = self.make_request(SOURCE)

    def new_pipeline(self, worker):
        def scan(*_):
            self.scans += 1
            return self.scanning

        return Pipeline(
            self.queue,
            self.store,
            worker,
            self.engine,
            binding_allowed=lambda _: self.binding,
            scanner=scan,
            evidence_allowed=lambda ref: ref.reviewed,
            now=lambda: self.clock,
        )

    def make_request(self, data, *, declared=None):
        access = AccessScope(
            "fixture-domain", "fixture-grant", "grant-r1", Visibility.PRIVATE, "host_managed"
        )
        integrity = Integrity(sha256(data).hexdigest(), len(data))
        source = ObjectRef(access, StorageClass.QUARANTINE, integrity)
        self.store.put(source, BytesIO(data))
        asset = Asset("asset-1", "recording-1", AssetKind.VIDEO, source, DAY, REF, format=declared)
        return Request(asset, Container.ISO_BMFF, Recipe.PREVIEW, self.analysis, self.edit)

    def revoke(self):
        revoked = ConsentEvent(self.holder, 1, ConsentAction.WITHDRAW, DAY, "owner", (REF,))
        self.policy = replace(
            self.policy, generation=self.policy.generation + 1, consent=(revoked,)
        )


class MediaJobTests(JobFixture):
    def test_idempotent_ready_receipt_and_revoked_open_reader(self):
        queued = self.pipeline.submit(self.request)
        self.assertEqual(self.pipeline.submit(self.request), queued)
        self.assertEqual(self.pipeline.run_next().state, State.READY)
        self.assertIsNone(self.pipeline.run_next())
        receipt = self.pipeline.receipt(queued.id)
        self.assertEqual(
            receipt["processing"]["output"]["asset"]["sha256"], sha256(OUTPUT).hexdigest()
        )
        self.assertEqual(
            receipt["rights_citations"],
            [{"evidence_id": REF.evidence_id, "source_revision": REF.source_revision}],
        )
        with self.pipeline.open_derivative(queued.id) as reader:
            self.assertEqual(reader.read(3), OUTPUT[:3])
            self.revoke()
            with self.assertRaisesRegex(ProcessingError, "rights_changed"):
                reader.read(3)
        self.assertIsNone(self.pipeline.receipt(queued.id))
        self.assertEqual(self.queue.status(queued.id).state, State.REVOKED)
        self.assertFalse(list(self.queue.directory.glob("quarantine-*")))

    def test_embedded_reference_missing_edit_oversize_and_scanner_hold(self):
        reference = self.pipeline.reference("provider-reference-1", REF)
        self.assertEqual(reference.state, State.REFERENCE)
        self.policy = replace(self.policy, generation=2, terms=self.terms[:1])
        request = self.request
        self.assertEqual(self.pipeline.submit(request).reason, "approval_required")
        self.assertIsNone(self.pipeline.run_next())
        self.assertEqual((self.scans, self.worker.probes), (0, 0))

        self.policy = replace(self.policy, generation=3, terms=self.terms)
        self.worker.worker.limits = Limits(input_bytes=len(SOURCE) - 1)
        self.assertEqual(
            self.pipeline.submit(replace(request, recipe=Recipe.PROXY)).reason, "byte_quota"
        )
        self.worker.worker.limits = Limits()
        self.assertEqual(self.pipeline.retry_hold(request.id).state, State.QUEUED)
        self.scanning = False
        self.assertEqual(self.pipeline.run_next().reason, "scan_hold")
        self.assertEqual((self.scans, self.worker.probes), (1, 0))
        with self.assertRaises(ContractError):
            self.pipeline.reference("https://example.invalid/video", REF)

    def test_rights_change_during_render_cancels_and_prevents_receipt(self):
        self.pipeline.submit(self.request)
        self.worker.before_verify = self.revoke
        status = self.pipeline.run_next()
        self.assertEqual((status.state, status.reason), (State.REVOKED, "rights_changed"))
        self.assertIsNone(self.pipeline.receipt(status.id))
        self.assertFalse(list(self.queue.directory.glob("quarantine-*")))

    def test_source_revision_and_metadata_changes_are_fresh_jobs(self):
        original = self.pipeline.submit(self.request)
        self.assertEqual(self.pipeline.run_next().state, State.READY)
        source_revision = replace(REF, source_revision="v2")
        updated = replace(self.request, asset=replace(self.request.asset, evidence=source_revision))
        self.assertNotEqual(updated.id, original.id)
        self.assertEqual(self.pipeline.submit(updated).state, State.QUEUED)
        self.assertEqual(self.pipeline.run_next().state, State.READY)
        self.assertEqual(self.pipeline.receipt(updated.id)["source_evidence"],
                         {"evidence_id": REF.evidence_id, "source_revision": "v2"})
        self.pipeline.evidence_allowed = lambda ref: ref == source_revision
        self.assertIsNone(self.pipeline.receipt(original.id))
        self.assertEqual(self.queue.status(original.id).state, State.REVOKED)
        self.assertIsNotNone(self.pipeline.receipt(updated.id))
        declared = replace(updated, asset=replace(updated.asset, format=MediaFormat(duration_ms=9_000)))
        self.assertNotEqual(declared.id, updated.id)
        self.pipeline.submit(declared)
        self.assertEqual(self.pipeline.run_next().reason, "metadata_conflict")

    def test_explicit_cancellation_invalidates_the_worker_lease(self):
        self.pipeline.submit(self.request)
        self.worker.before_verify = lambda: self.queue.cancel(self.request.id)
        self.assertEqual(self.pipeline.run_next().state, State.CANCELLED)
        self.assertIsNone(self.pipeline.receipt(self.request.id))
        self.assertFalse(list(self.queue.directory.glob("quarantine-*")))

    def test_unsupported_source_stays_in_validation_hold(self):
        self.worker.source_codec = "unapproved"
        self.pipeline.submit(self.request)
        status = self.pipeline.run_next()
        self.assertEqual((status.state, status.reason), (State.HELD, "unsupported_codec"))
        self.assertNotIn(("processing", None), self.queue.history(self.request.id))

    def test_failed_output_verification_and_edited_source_declaration(self):
        self.pipeline.submit(self.request)
        self.worker.fail = True
        status = self.pipeline.run_next()
        self.assertEqual(status.state, State.FAILED)
        self.assertIsNone(self.pipeline.receipt(status.id))
        other = self.make_request(SOURCE, declared=MediaFormat(duration_ms=9_000))
        other = replace(other, recipe=Recipe.ADAPTIVE_LOW)
        self.pipeline.submit(other)
        self.assertEqual(self.pipeline.run_next().reason, "metadata_conflict")
        report = self.pipeline.review(other.id)
        self.assertEqual(report["conflicts"][0]["declared"], 9_000)
        self.assertEqual(report["conflicts"][0]["measured"], 1_502)
        self.revoke()
        self.assertIsNone(self.pipeline.review(other.id))

    def test_expired_leases_replay_after_reopen_and_reject_stale_workers(self):
        self.pipeline.submit(self.request)
        now = DAY.timestamp()
        old = self.queue.lease(now, 10)
        self.assertIsNotNone(old)
        other = JobQueue(self.queue.directory, retries=1)
        self.addCleanup(other.close)
        self.assertIsNone(other.lease(now + 1, 10))
        latest = other.lease(now + 11, 10)
        self.assertIsNotNone(latest)
        self.assertNotEqual(old.token, latest.token)
        self.assertFalse(self.queue.advance(old, State.QUARANTINE, State.VALIDATING, now + 11))
        self.assertIsNone(other.lease(now + 22, 10))
        self.assertEqual(other.status(self.request.id).state, State.FAILED)
        self.assertIn(("failed", "lease_expired"), other.history(self.request.id))

    def test_expired_staging_directory_is_reaped_on_worker_restart(self):
        self.pipeline.submit(self.request)
        stale = self.queue.lease(DAY.timestamp(), 10)
        orphan = self.queue.directory / f"quarantine-{stale.token}"
        orphan.mkdir(mode=0o700)
        (orphan / "partial.bytes").write_bytes(b"synthetic abandoned stage")
        self.clock = DAY + timedelta(seconds=11)
        self.assertEqual(self.pipeline.run_next().state, State.READY)
        self.assertFalse(orphan.exists())
        self.assertEqual(self.queue.status(self.request.id).attempts, 2)

    def test_missing_source_and_corrupt_ready_object_fail_closed(self):
        self.pipeline.submit(self.request)
        asset_root = self.store.root
        [blob] = [file for file in asset_root.rglob("*") if file.is_file()]
        blob.write_bytes(b"corrupted")
        self.assertEqual(self.pipeline.run_next().reason, "input_integrity_mismatch")
        blob.write_bytes(SOURCE)
        other = replace(self.request, recipe=Recipe.PROXY)
        self.pipeline.submit(other)
        self.assertEqual(self.pipeline.run_next().state, State.READY)
        [derivative] = [file for file in asset_root.rglob("*") if file.is_file() and file != blob]
        derivative.write_bytes(b"corrupted output")
        self.assertIsNone(self.pipeline.receipt(other.id))
        self.assertEqual(self.queue.status(other.id).reason, "output_integrity_mismatch")


@unittest.skipUnless(
    os.environ.get("VJSTV_TEST_MEDIA_RUNTIME") == "1", "opt-in Linux FFmpeg integration"
)
class NativeMediaJobTests(JobFixture):
    def test_rights_to_verified_poster_or_preview_with_real_fixture(self):
        tools, source = worker_fixtures.native_fixture(self.root)
        request = self.make_request(source.read_bytes())
        pipeline = self.new_pipeline(Processor(Worker(tools)))
        for recipe in (Recipe.PREVIEW, Recipe.POSTER):
            selected = replace(request, recipe=recipe)
            self.assertEqual(pipeline.submit(selected).state, State.QUEUED)
            status = pipeline.run_next()
            self.assertEqual(status.state, State.READY, status)
            report = pipeline.receipt(selected.id)
            self.assertIn(report["processing"]["output"]["container"], ("iso_bmff", "png"))
            with pipeline.open_derivative(selected.id) as data:
                self.assertEqual(
                    sha256(data.read()).hexdigest(), report["output"]["integrity"]["sha256"]
                )
        self.revoke()
        self.assertIsNone(pipeline.receipt(selected.id))
