import json
from pathlib import Path
import unittest

from vjstv.contracts import ContractError
from vjstv.product import ProductSnapshot


class ProductSnapshotTests(unittest.TestCase):
    def setUp(self):
        fixture = Path(__file__).parent / "fixtures" / "product_snapshot_v1.json"
        self.payload = json.loads(fixture.read_text(encoding="utf-8"))
        self.snapshot = ProductSnapshot.parse(self.payload)

    def read(self, record, *, allowed=lambda _: True, revision=None):
        return self.snapshot.read_source(
            f"product:{record}", current_revision=revision or self.snapshot.revision, allowed=allowed
        )

    def test_revision_pinned_source_and_missing_binding(self):
        ref, text = self.read("worker-router")
        self.assertEqual(ref.source_revision, self.snapshot.revision)
        self.assertEqual(ref.locator, "worker/router.js#L12-L24")
        self.assertIn("status handler", text)
        self.assertIn("omits the telemetry binding", self.read("missing-binding")[1])

    def test_non_source_observations_cannot_be_used_as_current_source(self):
        for record in ("stale-readme", "tracked-output", "old-audit", "green-ci"):
            with self.subTest(record=record):
                self.assertIsNone(self.read(record))
        self.assertIsNone(self.read("active-deployment"))
        self.assertIsNone(self.read("observed-playback"))

    def test_revision_and_access_are_rechecked(self):
        admitted = {"product:worker-router"}

        def allowed(ref):
            return ref.evidence_id in admitted

        self.assertIsNotNone(self.read("worker-router", allowed=allowed))
        admitted.clear()
        self.assertIsNone(self.read("worker-router", allowed=allowed))
        self.assertIsNone(self.read("worker-router", revision="b" * 40))
        self.assertIsNone(self.read("moved-source"))
        self.assertIsNone(self.read("needs-review"))

    def test_rejects_unknown_versions_fields_and_duplicate_ids(self):
        with self.assertRaises(ContractError):
            ProductSnapshot.parse({**self.payload, "schema_version": "2"})
        with self.assertRaises(ContractError):
            ProductSnapshot.parse({**self.payload, "credential": "synthetic"})
        item = self.payload["observations"][0]
        with self.assertRaises(ContractError):
            ProductSnapshot.parse({**self.payload, "observations": [item, item]})

    def test_rejects_escaping_locator_and_private_observations(self):
        item = self.payload["observations"][0]
        for fields in ({"locator": "../private/file#L1-L2"}, {"classification": "PRIVATE"},
                       {"locator": "worker/router.js#L24-L12"}):
            with self.subTest(fields=fields), self.assertRaises(ContractError):
                evidence = {**item["evidence"], **fields}
                ProductSnapshot.parse({**self.payload, "observations": [{**item, "evidence": evidence}]})
