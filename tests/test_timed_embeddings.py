from dataclasses import replace
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from evals.av_analysis.replay import PIN, source_and_access
from test_inference_broker import fixture_manifest
from vjstv.audio import PCM
from vjstv.contracts import ContractError, Visibility
from vjstv.embeddings import (
    Artifact,
    BrokerTextEncoder,
    FixtureEncoder,
    Input,
    Modality,
    Space,
    Vector,
    encode,
    encode_public_query,
)
from vjstv.embeddings.fingerprints import Timeline, find_shift
from vjstv.embeddings.index import Dependency, Revocations, VectorIndex, grant_key
from vjstv.inference.broker import Broker
from vjstv.inference.client import Route, Router
from vjstv.inference.manifest import Bundle, Manifest
from vjstv.scenes import Frame
from vjstv.timed_media import PURPOSE

SPACE = Space("fixture-cross-modal", PIN, "a" * 64, 4, tuple(Modality))


class VectorTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.ledger = Revocations(self.root / "revocations.sqlite")
        self.addCleanup(self.ledger.close)
        self.index = VectorIndex(self.root / "vectors.sqlite", self.ledger)
        self.addCleanup(self.index.close)
        self.bindings = set()
        self.admitted_evidence = set()
        _, access = source_and_access(1000, "0" * 64)
        self.access = replace(
            access,
            binding_allowed=lambda source, digest: (source, digest) in self.bindings,
            model_allowed=lambda *_: True,
            evidence_allowed=lambda evidence: evidence in self.admitted_evidence
            or access.evidence_allowed(evidence),
        )

    def item(self, sample, values, evidence=None, space=SPACE):
        source, _ = source_and_access(1000, sample.digest)
        source = replace(
            source, asset_sha256=sample.digest, extraction=evidence or source.extraction
        )
        self.admitted_evidence.add(source.extraction)
        self.bindings.add((source, sample.digest))
        encoder = FixtureEncoder(space, {(sample.modality, sample.digest): values})
        return encode(source, sample, encoder, self.access)

    def test_modalities_roundtrip_reopen_and_consent_filter(self):
        red = Frame(0, 1, 1, b"\xff\0\0")
        samples = {
            Modality.TEXT: "geometric abstraction",
            Modality.IMAGE: red,
            Modality.VIDEO: (red, replace(red, at_ms=500)),
            Modality.AUDIO: PCM(bytes(32000)),
        }
        rows = tuple(
            self.item(Input(modality, payload), (1, index, 0, 0))
            for index, (modality, payload) in enumerate(samples.items())
        )
        query = Vector.unit(SPACE, Modality.TEXT, (1, 1, 0, 0))
        self.assertEqual(self.index.replace(rows, self.access, expected_generation=0), 1)
        reopened = VectorIndex(self.root / "vectors.sqlite", self.ledger)
        self.addCleanup(reopened.close)
        first = reopened.search(query, self.access)
        self.assertEqual(first[0].artifact.vector.modality, Modality.IMAGE)
        self.assertEqual(first, self.index.search(query, self.access))
        self.assertEqual(Artifact.parse(rows[0].to_wire()), rows[0])
        self.bindings.remove((rows[1].source, rows[1].input_sha256))
        self.assertNotIn(rows[1], {hit.artifact for hit in reopened.search(query, self.access)})

    def test_dimensions_model_switch_and_rejected_reindex_preserve_state(self):
        row = self.item(Input(Modality.TEXT, "old"), (1, 0, 0, 0))
        self.index.replace((row,), self.access, expected_generation=0)
        new_space = replace(SPACE, dimensions=2, preprocessing_sha256="b" * 64)
        other = self.item(Input(Modality.TEXT, "new"), (1, 0), space=new_space)
        for values in ((0, 0), (1,), (1, float("nan")), (True, 1)):
            with self.subTest(values=values), self.assertRaises(ContractError):
                Vector.unit(new_space, Modality.TEXT, values)
        with self.assertRaises(ContractError):
            row.vector.cosine(other.vector)
        with self.assertRaises(ContractError):
            self.index.replace((other,), self.access, expected_generation=0)
        self.assertEqual(self.index.search(row.vector, self.access)[0].artifact, row)
        self.index.replace((other,), self.access, expected_generation=1)
        self.assertEqual(self.index.search(row.vector, self.access), ())
        self.assertEqual(self.index.search(other.vector, self.access)[0].artifact, other)

    def test_revocation_remains_effective_when_vector_database_is_restored(self):
        row = self.item(Input(Modality.TEXT, "withdrawn"), (1, 0, 0, 0))
        self.index.replace((row,), self.access, expected_generation=0)
        backup = self.root / "old.sqlite"
        shutil.copyfile(self.root / "vectors.sqlite", backup)
        backup.chmod(0o600)
        self.assertTrue(self.ledger.add(Dependency.GRANT, grant_key(row.source)))
        self.assertEqual(self.index.search(row.vector, self.access), ())
        self.assertEqual(self.index.prune_revoked(), 1)
        restored = VectorIndex(backup, self.ledger)
        self.addCleanup(restored.close)
        self.assertEqual(restored.search(row.vector, self.access), ())
        with self.assertRaises(PermissionError):
            restored.replace((row,), self.access, expected_generation=1)

    def test_private_artifact_never_enters_public_ranks(self):
        public = self.item(Input(Modality.TEXT, "public evidence"), (2, 1, 0, 0))
        restricted = self.item(
            Input(Modality.TEXT, "private evidence"),
            (1, 0, 0, 0),
            replace(public.source.extraction, classification=Visibility.PRIVATE),
        )
        self.index.replace((public, restricted), self.access, expected_generation=0)
        self.assertEqual(self.index.search(restricted.vector, self.access)[0].artifact, public)
        self.assertEqual(
            self.index.search(restricted.vector, self.access, public=False)[0].artifact, restricted
        )

    def test_shifted_excerpt_and_repetitive_nonmatch(self):
        left = self.item(Input(Modality.TEXT, "left"), (1, 0, 0, 0))
        right = self.item(Input(Modality.TEXT, "right"), (1, 0, 0, 0))
        a, b, c, d = (item * 64 for item in "abcd")
        first = Timeline(
            left.source, left.input_sha256, 200, ((0, a), (200, b), (400, c), (600, d))
        )
        second = Timeline(right.source, right.input_sha256, 200, ((0, b), (200, c), (400, d)))
        shift = find_shift(first, second, self.access, self.ledger)
        self.assertEqual((shift.aligned_samples, shift.offset_ms), (3, -200))
        repeating = replace(second, samples=((0, b), (200, b), (400, b)))
        self.assertIsNone(find_shift(first, repeating, self.access, self.ledger))


class TextBrokerTests(unittest.TestCase):
    def test_embedding_request_uses_existing_local_wire(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            raw = fixture_manifest(root / "model", {"geometric": {"output": [0.2, 0.8]}})
            raw["purposes"].append(PURPOSE)
            manifest = Manifest.parse(raw)
            socket = root / "embeddings.sock"
            broker = Broker(
                socket,
                Bundle(root / "model", manifest, manifest.digest),
                enabled=lambda: True,
                approved=lambda _: True,
            )
            thread = Thread(target=broker.serve, daemon=True)
            thread.start()
            try:
                router = Router(
                    (Route(manifest, socket, "embedding", PURPOSE),),
                    admitted=lambda _: True,
                    enabled=lambda: True,
                )
                space = replace(
                    SPACE,
                    dimensions=2,
                    modalities=(Modality.TEXT,),
                    pin=replace(PIN, manifest_sha256=manifest.digest.removeprefix("sha256:")),
                )
                result = encode_public_query(
                    "geometric", BrokerTextEncoder(router, space), lambda *_: True
                )
                self.assertEqual(result, Vector.unit(space, Modality.TEXT, (0.2, 0.8)))
            finally:
                broker.close()
                thread.join(2)
