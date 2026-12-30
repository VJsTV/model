import unittest
from contract_cases import PARSERS, cases
from vjstv.contracts import (ContractError, EvidenceRef, ModelRequest, ModelResult, Visibility)


class ContractTests(unittest.TestCase):
    def test_wire_fixtures(self):
        for kind, body, accepted in cases():
            with self.subTest(kind=kind, body=body):
                if accepted:
                    self.assertEqual(PARSERS[kind](body).schema_version, "1")
                else:
                    with self.assertRaises(ContractError):
                        PARSERS[kind](body)

    def test_legacy_evidence_defaults_to_v1(self):
        ref = EvidenceRef.parse({"evidence_id": "id", "source_revision": "rev", "locator": "local",
                                 "classification": "PUBLIC", "reviewed": True})
        self.assertEqual(ref.schema_version, "1")

    def test_strict_version(self):
        with self.assertRaises(ContractError):
            EvidenceRef("id", "rev", "local", Visibility.PUBLIC, True, "2")

    def test_private_evidence_classification(self):
        e = EvidenceRef("id", "rev", "local", Visibility.PRIVATE, False)
        self.assertFalse(e.reviewed)

    def test_missing_source(self):
        with self.assertRaises(ContractError):
            EvidenceRef("id", "", "local", Visibility.PUBLIC, True)

    def test_extra_field(self):
        with self.assertRaises(ContractError):
            EvidenceRef.parse({"evidence_id": "id", "source_revision": "rev", "locator": "local", "classification": "PUBLIC", "reviewed": True, "secret": "none"})

    def test_unsupported_capability(self):
        with self.assertRaises(ContractError):
            ModelRequest("reboot", "trace", (), purpose="production_restart")

    def test_bad_result(self):
        with self.assertRaises(ContractError):
            ModelResult("trace", "uncited", (), False)

    def test_false_abstention(self):
        with self.assertRaises(ContractError):
            ModelResult("trace", "unknown", ("e1",), True)
