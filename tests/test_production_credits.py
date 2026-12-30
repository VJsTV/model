from dataclasses import replace
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from vjstv.contracts import ContractError, EvidenceRef, Visibility
from vjstv.identity import IdentityAccess, IdentityIndex, Mention
from vjstv.identity.contracts import ClaimState, IdentitySnapshot
from vjstv.identity.review import ReviewChange, ReviewJournal
from vjstv.studios import ContextKind, ProductionAccess, ProductionIndex, Relation, Role
from vjstv.studios.intake import studio_claims

ROOT = Path(__file__).parent / "fixtures"
TODAY = date(2026, 1, 1)


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = IdentitySnapshot.parse(
            json.loads((ROOT / "creative-identities.v1.json").read_bytes())
        )
        self.raw = json.loads((ROOT / "creative-production.v1.json").read_bytes())
        self.production = ProductionIndex.parse(self.snapshot, self.raw)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.approved = set()
        self.blocked = set()
        self.hidden = set()
        root = Path(folder.name)
        self.journal = ReviewJournal(
            root / "review.sqlite",
            self.snapshot,
            review_verified=lambda row: row.digest in self.approved,
            evidence_allowed=lambda ref: ref.evidence_id not in self.blocked,
        )
        self.addCleanup(self.journal.close)
        self.identities = IdentityIndex(self.snapshot, self.journal)

    def view(self, day=TODAY, public=True):
        identity = self.identities.view(
            IdentityAccess(
                lambda entity: entity.entity_id not in self.hidden,
                lambda ref: ref.evidence_id not in self.blocked,
                public,
            ),
            as_of=day,
        )
        return self.production.view(
            identity,
            ProductionAccess(
                lambda _: True,
                lambda _: True,
                lambda _: True,
                lambda row: row.proof.evidence.evidence_id not in self.blocked,
                lambda row: row.proof.evidence.evidence_id not in self.blocked,
            ),
        )

    def test_exact_context_production_teams_and_no_member_inference(self):
        project = self.view().credits_for_target(ContextKind.PROJECT, "project-1")
        self.assertEqual(
            {(row.subject_id, row.role_id) for row in project},
            {("studio-a", Role.PRODUCTION_STUDIO), ("studio-b", Role.PRODUCTION_STUDIO)},
        )
        self.assertFalse(self.view().credits_for_entity("artist-aurora-b"))
        self.assertEqual(
            {edge.role_id for edge in self.view().credits_for_target(ContextKind.WORK, "work-1")},
            {Role.VISUAL_ARTIST},
        )
        roles = {
            edge.role_id
            for edge in self.view().credits_for_target(ContextKind.PERFORMANCE, "performance-1")
        }
        self.assertEqual(
            roles,
            {
                Role.VJ,
                Role.DEVELOPER,
                Role.PROJECTION_MAPPING_SPECIALIST,
                Role.AUDIOVISUAL_TECHNICIAN,
                Role.FILMMAKER,
                Role.PRODUCTION_CREW,
            },
        )
        self.assertEqual(project[0].attribution_fields()["role_id"], "production_studio")
        self.assertNotIn(
            "creative_director", json.dumps(self.view().public_profile("artist-aurora-a").to_wire())
        )

    def test_historical_and_disputed_affiliations_and_private_client(self):
        self.assertEqual(self.view().affiliations_for("artist-aurora-a"), ())
        [former] = self.view(date(2024, 1, 1)).affiliations_for("artist-aurora-a")
        self.assertEqual((former.relation, former.counterpart_id), (Relation.MEMBER, "studio-a"))
        [current] = self.view().affiliations_for("artist-aurora-b")
        self.assertEqual(current.counterpart_id, "studio-b")
        self.assertFalse(self.view(date(2026, 3, 1)).affiliations_for("artist-aurora-b"))
        self.assertNotIn(
            Relation.CLIENT, {row.relation for row in self.view().affiliations_for("studio-a")}
        )
        self.assertIn(
            Relation.CLIENT,
            {row.relation for row in self.view(public=False).affiliations_for("studio-a")},
        )
        self.assertIn(
            Relation.COLLABORATOR,
            {row.relation for row in self.view().affiliations_for("studio-a")},
        )
        self.assertFalse(self.view().affiliations_for("artist-near"))

    def test_credit_period_uses_performance_date_and_studio_aliases_use_lookup_date(self):
        performance = next(row for row in self.raw["targets"] if row["kind"] == "performance")
        performance["occurred_on"] = "2024-12-01"
        vj_credit = next(row for row in self.raw["credits"] if row["role"] == "vj")
        vj_credit["period"] = {"from_date": "2024-12-01", "until_date": "2024-12-02"}
        self.production = ProductionIndex.parse(self.snapshot, self.raw)
        rows = self.view().credits_for_target(ContextKind.PERFORMANCE, performance["target_id"])
        self.assertIn(Role.VJ, {edge.role_id for edge in rows})
        self.blocked.add("e:performance-vj")
        rows = self.view().credits_for_target(ContextKind.PERFORMANCE, performance["target_id"])
        self.assertNotIn(Role.VJ, {edge.role_id for edge in rows})
        mention = Mention("Original Fixture Studio")
        historical = self.view(date(2024, 12, 31)).identity.resolve(mention)
        self.assertIn("studio-a", {row.entity_id for row in historical.candidates})
        self.assertEqual(self.view().identity.resolve(mention).status, "not_found")

    def test_public_display_name_after_merge_into_an_alias_only_identity(self):
        proof = EvidenceRef("review-fixture", "r1", "fixture:review", Visibility.PUBLIC, True)
        merge = ReviewChange(
            "merge-1",
            self.snapshot.digest,
            1,
            "merge",
            "artist-aurora-a",
            "artist-import",
            "reviewer",
            "receipt-1",
            TODAY,
            "owner_confirmation",
            (proof,),
        )
        self.approved.add(merge.digest)
        self.journal.append(merge)
        profile = self.view().public_profile("artist-import")
        self.assertEqual(profile.display_name.text, "Auróra Grid")
        self.assertIn("Fold Pattern", {alias.text for alias in profile.aliases})

    def test_provenance_profile_withholds_private_claims_and_live_withdrawal(self):
        public = self.view().public_profile("artist-aurora-a")
        self.assertEqual(public.display_name.text, "Auróra Grid")
        self.assertIn("オーロラ・グリッド", {name.text for name in public.aliases})
        self.assertNotIn("Unlisted equipment", json.dumps(public.to_wire()))
        self.assertEqual(public.display_name.proof.evidence.source_revision, "synthetic-v1")
        self.assertFalse(self.view().public_profile("private-artist"))
        with self.assertRaises(PermissionError):
            self.view(public=False).public_profile("artist-aurora-a")
        self.blocked.add("e:performance-vj")
        self.assertNotIn(
            Role.VJ,
            {edge.role_id for edge in self.view().credits_for_practitioner("practitioner-17")},
        )
        self.hidden.add("studio-a")
        self.assertEqual(
            {
                edge.subject_id
                for edge in self.view().credits_for_target(ContextKind.PROJECT, "project-1")
            },
            {"studio-b"},
        )

    def test_merge_and_split_preserve_original_credit_edges(self):
        manifest = self.production.to_wire()
        signed = EvidenceRef("review-fixture", "r1", "fixture:review", Visibility.PUBLIC, True)
        merged = ReviewChange(
            "merge-1",
            self.snapshot.digest,
            1,
            "merge",
            "artist-import",
            "artist-aurora-a",
            "reviewer",
            "receipt-1",
            TODAY,
            "owner_confirmation",
            (signed,),
        )
        self.approved.add(merged.digest)
        self.journal.append(merged)
        candidates = [
            edge
            for edge in self.view().credits_for_practitioner("practitioner-17")
            if edge.role_id is Role.DEVELOPER
        ]
        [edge] = candidates
        self.assertEqual(
            (edge.subject_id, edge.source_subject_id, edge.claim_id),
            ("artist-aurora-a", "artist-import", "performance-dev"),
        )
        split = replace(
            merged,
            change_id="split-1",
            generation=2,
            action="split",
            basis="identity_correction",
            reverses="merge-1",
            approval_id="receipt-2",
        )
        self.approved.add(split.digest)
        self.journal.append(split)
        self.assertNotIn(
            Role.DEVELOPER,
            {edge.role_id for edge in self.view().credits_for_practitioner("practitioner-17")},
        )
        self.assertEqual(
            self.view().credits_for_entity("artist-import")[0].subject_id, "artist-import"
        )
        self.assertEqual(self.production.to_wire(), manifest)

    def test_registry_validation_and_studio_import_remain_review_drafts(self):
        reloaded = ProductionIndex.parse(
            self.snapshot, json.loads(json.dumps(self.production.to_wire()))
        )
        self.assertEqual(reloaded.to_wire(), self.production.to_wire())
        self.raw["credits"][0]["subject_id"] = "missing"
        with self.assertRaisesRegex(ContractError, "missing subject"):
            ProductionIndex.parse(self.snapshot, self.raw)
        source = EvidenceRef("e:studio-import", "r1", "fixture:studio", Visibility.PUBLIC, True)
        draft = studio_claims(
            "studio-a",
            {
                "studio_type": "studio",
                "equipment": ["Synthetic controller"],
                "projects": ["Unlinked display name"],
                "social": ["https://example.invalid/studio-a"],
            },
            source,
        )
        self.assertEqual(draft.unresolved_projects, ("Unlinked display name",))
        self.assertTrue(all(row.proof.state is ClaimState.PENDING for row in draft.profile_claims))
