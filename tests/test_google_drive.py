import unittest
from dataclasses import replace

from vjstv.contracts import ContractError
from vjstv.drive import (
    AdmissionRegister, FakeDrive, FactState, InventoryIssue, ResearchRecord, ResearchState,
    RevisionContent, RightsState, TestState,
)
from vjstv.google_drive import DriveEntry, DriveEntryKind, GoogleDriveSource


def record(source_id="document", parent_id="root", **changes):
    return replace(ResearchRecord(source_id, "r1", "  Synthetic    inventory ", parent_id, "VJsTV"),
                   **changes)


class SyntheticReader:
    def __init__(self, pages):
        self.pages = pages
        self.reads = []
        self.revision = "r1"

    def list_children(self, parent_id, cursor):
        return self.pages[parent_id, cursor]

    def read_revision(self, root_id, source_id, revision, max_bytes):
        self.reads.append((root_id, source_id, revision, max_bytes))
        return RevisionContent(self.revision, b"synthetic")


class DriveInventoryTests(unittest.TestCase):
    def approve(self, register, key="document"):
        self.assertTrue(register.review(key, "r1", reviewer_verified=True,
                                       rights=RightsState.VERIFIED, facts=FactState.VERIFIED,
                                       tests=TestState.NOT_EXECUTED))
        self.assertTrue(register.admit(key, "r1", True))

    def test_scoped_traversal_and_revision_read(self):
        child = record(parent_id="subfolder")
        reader = SyntheticReader({
            ("root", None): ([], "second"),
            ("root", "second"): ([DriveEntry(record("subfolder"), DriveEntryKind.FOLDER),
                                   DriveEntry(record("foreign", "unrelated")),
                                   DriveEntry(record("shortcut"), DriveEntryKind.SHORTCUT),
                                   DriveEntry(record("inaccessible"), DriveEntryKind.INACCESSIBLE)], None),
            ("subfolder", None): ([DriveEntry(child)], None),
        })
        source = GoogleDriveSource(reader, "root")
        register = AdmissionRegister()
        self.assertEqual(register.reconcile(source), 4)
        self.assertEqual(register.records["document"].title, "Synthetic inventory")
        self.assertEqual(register.records["document"].to_manifest()["schema_version"], "1")
        self.assertEqual(register.records["foreign"].issue, InventoryIssue.OUTSIDE_ROOT)
        self.assertEqual(register.records["shortcut"].issue, InventoryIssue.SHORTCUT)
        self.assertEqual(register.records["inaccessible"].issue, InventoryIssue.INACCESSIBLE)
        self.assertEqual(reader.reads, [])
        for key in ("foreign", "shortcut", "inaccessible"):
            with self.assertRaises(PermissionError):
                source.read_revision(key, "r1", 100)
        self.assertEqual(source.read_revision("document", "r1", 100).content, b"synthetic")
        self.assertEqual(reader.reads, [("root", "document", "r1", 100)])
        reader.revision = "r2"
        with self.assertRaisesRegex(ContractError, "revision changed"):
            source.read_revision("document", "r1", 100)

    def test_duplicate_titles_do_not_merge_and_metadata_conflict_is_quarantined(self):
        register = AdmissionRegister()
        known = record()
        other = record("other")
        self.assertEqual(register.reconcile(FakeDrive([[known, other], [], [known]])), 2)
        self.approve(register)
        self.assertEqual(register.reconcile(FakeDrive([[known, other], [known]])), 2)
        self.assertTrue(register.can_retrieve("document", "r1", access="PRIVATE"))
        register.reconcile(FakeDrive([[known], [replace(known, revision="r2"), known]]))
        self.assertEqual(register.records["document"].issue, InventoryIssue.CONFLICTING_METADATA)
        self.assertNotIn("other", register.records)
        self.assertFalse(register.can_retrieve("document", "r1", access="PRIVATE"))
        self.assertFalse(register.admit("document", "r1", True))

    def test_revision_and_access_changes_require_fresh_review(self):
        register = AdmissionRegister()
        current = record(access="PUBLIC")
        register.reconcile(FakeDrive([[current]]))
        self.approve(register)
        for row in (replace(current, access="RESTRICTED"), replace(current, revision="r2")):
            register.reconcile(FakeDrive([[row]]))
            self.assertEqual(register.records["document"].state, ResearchState.REVIEW_PENDING)
            self.assertEqual(register.records["document"].rights, RightsState.NOT_VERIFIED)
            self.assertEqual(register.records["document"].tests, TestState.NOT_EXECUTED)
            self.assertFalse(register.can_retrieve("document", row.revision, access="PRIVATE"))

    def test_source_cannot_assert_review_or_restore_withdrawal(self):
        register = AdmissionRegister()
        forged = record(state=ResearchState.ADMITTED, rights=RightsState.VERIFIED,
                        tests=TestState.PASSED, facts=FactState.VERIFIED)
        register.reconcile(FakeDrive([[forged]]))
        self.assertFalse(register.can_retrieve("document", "r1", access="PRIVATE"))
        self.assertEqual(register.records["document"].tests, TestState.NOT_EXECUTED)
        self.approve(register)
        register.withdraw("document")
        register.reconcile(FakeDrive([[replace(forged, revision="r2")]]))
        self.assertFalse(register.admit("document", "r2", True))
        self.assertEqual(register.records["document"].state, ResearchState.WITHDRAWN)

    def test_interrupted_or_cyclic_inventory_never_publishes_partial_metadata(self):
        register = AdmissionRegister()
        register.reconcile(FakeDrive([[record()]]))
        self.approve(register)
        reader = SyntheticReader({("root", None): ([DriveEntry(record("other"))], "next")})
        source = GoogleDriveSource(reader, "root")
        with self.assertRaises(KeyError):
            register.reconcile(source)
        self.assertTrue(register.can_retrieve("document", "r1", access="PRIVATE"))
        reader.pages["root", "next"] = [], "next"
        with self.assertRaisesRegex(ContractError, "pagination cycle"):
            register.reconcile(source)
        self.assertEqual(list(register.records), ["document"])
        with self.assertRaises(PermissionError):
            source.read_revision("other", "r1", 100)

    def test_denied_folder_is_not_traversed_and_conflicting_parent_aborts(self):
        denied = DriveEntry(record("denied", rights=RightsState.DENIED), DriveEntryKind.FOLDER)
        allowed = DriveEntry(record("folder"), DriveEntryKind.FOLDER)
        reader = SyntheticReader({("root", None): ([denied, allowed], None),
                                  ("folder", None): ([], None)})
        source = GoogleDriveSource(reader, "root")
        register = AdmissionRegister()
        self.assertEqual(register.reconcile(source), 1)
        self.assertEqual(register.records["denied"].rights, RightsState.DENIED)
        reader.pages["folder", None] = (
            [DriveEntry(record("folder", "folder"), DriveEntryKind.FOLDER)], None
        )
        with self.assertRaisesRegex(ContractError, "conflicting Drive folder parents"):
            register.reconcile(source)

    def test_factual_contradiction_cannot_be_admitted_as_verified_rights(self):
        register = AdmissionRegister()
        register.reconcile(FakeDrive([[record()]]))
        self.assertTrue(register.review("document", "r1", reviewer_verified=True,
                                       rights=RightsState.VERIFIED, facts=FactState.CONTRADICTORY,
                                       tests=TestState.PASSED))
        self.assertFalse(register.admit("document", "r1", True))
        self.assertFalse(register.can_retrieve("document", "r1", access="PRIVATE"))

    def test_inventory_replacement_during_revision_read_discards_old_bytes(self):
        class MovingReader(SyntheticReader):
            def read_revision(self, root_id, source_id, revision, max_bytes):
                self.pages[(root_id, None)] = ([], None)
                source.page(None)
                return RevisionContent(revision, b"synthetic stale bytes")

        reader = MovingReader({("root", None): ([DriveEntry(record())], None)})
        source = GoogleDriveSource(reader, "root")
        source.page(None)
        with self.assertRaisesRegex(ContractError, "inventory changed"):
            source.read_revision("document", "r1", 100)
        with self.assertRaises(PermissionError):
            source.read_revision("document", "r1", 100)
