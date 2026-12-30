from dataclasses import replace
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from vjstv.contracts import ContractError, EvidenceRef, Visibility
from vjstv.identity import IdentityAccess, IdentityIndex, Mention
from vjstv.identity.contracts import Anchor, AnchorKind, EntityKind, IdentitySnapshot, canonical_url, name_key
from vjstv.identity.review import ReviewChange, ReviewJournal

FIXTURE = Path(__file__).parent / "fixtures/creative-identities.v1.json"
DAY = date(2026,1,1)


def fixture_snapshot():
    return IdentitySnapshot.parse(json.loads(FIXTURE.read_bytes()))


class CreativeIdentityTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = fixture_snapshot()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/"reviews.sqlite"
        self.approved = set()
        self.blocked = set()
        self.verified_mentions = set()
        self.journal = self.open_journal()
        self.addCleanup(self.journal.close)
        self.index = IdentityIndex(self.snapshot,self.journal)

    def open_journal(self):
        return ReviewJournal(self.path,self.snapshot,review_verified=lambda change:change.digest in self.approved,
                             evidence_allowed=lambda ref:ref.evidence_id not in self.blocked)

    def view(self, day=DAY):
        return self.index.view(IdentityAccess(lambda _:True,lambda ref:ref.evidence_id not in self.blocked,
                               anchor_verified=lambda item:item in self.verified_mentions),as_of=day)

    def change(self, action="merge", generation=1, **overrides):
        fields = dict(change_id=f"decision-{generation}",snapshot_digest=self.snapshot.digest,generation=generation,
            action=action,source_id="artist-import",target_id="artist-aurora-a",reviewer_id="fixture-reviewer",
            approval_id=f"approval-{generation}",reviewed_on=DAY,basis="owner_confirmation" if action=="merge" else "identity_correction",
            evidence=(EvidenceRef("e:review","revision:1","fixture:review",Visibility.PUBLIC,True),),reverses=None)
        return ReviewChange(**{**fields,**overrides})

    def test_roundtrip_normalization_and_namesakes(self):
        self.assertEqual(self.snapshot,IdentitySnapshot.parse(json.loads(json.dumps(self.snapshot.to_wire()))))
        self.assertEqual(name_key("  ＡURÓRA  Grid "),name_key("Auróra Grid"))
        result = self.view().resolve(Mention("Auróra Grid"))
        self.assertEqual(result.status,"ambiguous")
        self.assertIn("collective-a",{row.entity_id for row in result.candidates})
        people = self.view().resolve(Mention("Auróra Grid",EntityKind.PERSON))
        self.assertNotIn("collective-a",{row.entity_id for row in people.candidates})
        self.assertEqual(people.status,"ambiguous")
        self.assertTrue(any(group.signal=="reviewed_name" for group in self.view().duplicate_groups()))
        near = self.view().resolve(Mention("Aurora Gridz"))
        self.assertTrue(any("similar_reviewed_name" in item.signals for item in near.candidates))
        self.assertIsNone(near.resolved_id)

    def test_reviewed_alias_dates_and_non_latin_input(self):
        for text in ("オーロラ・グリッド","Aurora Guriddo","Grid Phase"):
            result = self.view().resolve(Mention(text))
            self.assertIn("artist-aurora-a",{item.entity_id for item in result.candidates})
        self.assertEqual(self.view().resolve(Mention("Grid Echo")).status,"not_found")
        self.assertEqual(self.view(date(2024,12,31)).resolve(Mention("Grid Echo")).status,"review")
        self.assertEqual(self.view().resolve(Mention("Hidden Synthetic Person")).status,"not_found")
        self.assertEqual(self.view().practitioner("practitioner-17")[0],"artist-aurora-a")

    def test_trusted_source_keys_before_names_and_shared_urls(self):
        stored = self.index.entities["artist-aurora-a"].anchors
        source = stored[0]
        mention = Mention("Grid Phase",anchors=(source,))
        self.assertIsNone(self.view().resolve(mention).resolved_id)
        self.verified_mentions.add(source)
        self.assertEqual(self.view().resolve(mention).resolved_id,"artist-aurora-a")
        shared = stored[2]
        self.verified_mentions.add(shared)
        self.assertEqual(self.view().resolve(Mention(anchors=(shared,))).status,"ambiguous")
        self.assertEqual(canonical_url("HTTPS://EXAMPLE.INVALID:443/Identity"),"https://example.invalid/Identity")
        with self.assertRaises(ContractError):
            canonical_url("https://example.invalid/id?token=fixture-secret")
        self.blocked.add(source.proof.evidence.evidence_id)
        self.assertIsNone(self.view().resolve(mention).resolved_id)

    def test_reviewed_merge_persistence_and_reversible_split(self):
        change = self.change()
        with self.assertRaises(PermissionError):
            self.journal.append(change)
        self.approved.add(change.digest)
        old = self.view()
        self.assertTrue(self.journal.append(change))
        self.assertFalse(self.journal.append(change))
        self.assertFalse(old.current())
        reloaded = self.open_journal()
        self.addCleanup(reloaded.close)
        self.assertEqual(reloaded.history(),(change,))
        merged = IdentityIndex(self.snapshot,reloaded).view(self.view().access,as_of=DAY)
        self.assertEqual(merged.canonical("artist-import"),"artist-aurora-a")
        self.assertIn("Fold Pattern",{claim.text for _,claim in merged.claims("artist-aurora-a") if hasattr(claim,"text")})
        reverse = self.change("split",2,reverses=change.change_id)
        self.approved.add(reverse.digest)
        self.assertTrue(reloaded.append(reverse))
        self.assertEqual(self.view().canonical("artist-import"),"artist-import")
        self.assertNotIn("Fold Pattern",{claim.text for _,claim in self.view().claims("artist-aurora-a") if hasattr(claim,"text")})

    def test_merge_conflicting_types_stale_review_and_withdrawn_basis(self):
        with self.assertRaisesRegex(ContractError,"non-name"):
            self.change(basis="same_name")
        invalid = self.change(target_id="collective-a")
        self.approved.add(invalid.digest)
        with self.assertRaisesRegex(ContractError,"incompatible"):
            self.journal.append(invalid)
        change = self.change()
        self.approved.add(change.digest)
        self.journal.append(change)
        stale = self.change(source_id="artist-near",change_id="different",approval_id="different")
        self.approved.add(stale.digest)
        with self.assertRaisesRegex(ContractError,"stale"):
            self.journal.append(stale)
        self.blocked.add("e:review")
        self.assertIsNone(self.view().canonical("artist-import"))
