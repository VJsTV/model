from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest

from vjstv.contracts import ContractError, Decision, EvidenceRef, Visibility
from vjstv.index import EvidenceIndex
from vjstv.memory import EngineeringMemory, EvidencePin, Record, digest
from vjstv.rights import (
    ConsentAction, ConsentEvent, RenditionRights, Rightsholder, RightsAction, RightsLayer, RightsScope,
    RightsTerm, RightsUse,
)
from vjstv.rights_policy import RightsDependencies, RightsEngine, RightsPolicy, RightsReason

NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
NEXT = NOW + timedelta(hours=1)


def evidence(key):
    return EvidenceRef(key, "source-r1", "private-synthetic-locator", Visibility.PRIVATE, True)


class RightsPolicyTests(unittest.TestCase):
    def setUp(self):
        self.holders = {layer: Rightsholder(layer, f"synthetic-{layer.value}") for layer in RightsLayer}
        self.scope = RightsScope("synthetic-licensee", "edition-1", "rendition-1", "media-r1", "/preview",
                                 RightsAction.EMBED, "editorial-preview")
        self.use = RightsUse(self.scope, "FI", "bundle-r1")
        self.profile = RenditionRights(*self.scope.rendition, tuple(self.holders.values()), frozenset(),
                                      (evidence("rendition-lineage"),))
        self.terms = tuple(RightsTerm(holder, self.scope, f"agreement-{layer.value}", "term-r1", Decision.ALLOW,
                                      frozenset({"FI"}), NOW - timedelta(hours=1), NEXT,
                                      (evidence(f"evidence-{layer.value}"),))
                           for layer, holder in self.holders.items())
        self.snapshot = RightsPolicy(1, "bundle-r1", (self.profile,), self.terms)
        self.set_snapshot(self.snapshot)
        self.reviewed = set()
        self.unavailable_evidence = set()
        self.engine = RightsEngine(lambda: self.snapshot, lambda: self.authority,
                                   admit_evidence=lambda ref, use: ref.evidence_id not in self.unavailable_evidence,
                                   verify_consent_review=lambda event: event in self.reviewed)

    def set_snapshot(self, snapshot):
        self.snapshot = snapshot
        self.authority = snapshot.head

    def test_synthetic_decision_replay(self):
        cases = json.loads((Path(__file__).parent / "fixtures/layered_rights_replay_v1.json").read_text())["cases"]
        initial = self.snapshot
        for case in cases:
            with self.subTest(case=case["name"]):
                self.set_snapshot(initial)
                mutation = case["mutation"]
                use, now = self.use, NOW
                if mutation in {"broadcast", "campaign", "training"}:
                    action = {"broadcast": RightsAction.BROADCAST, "campaign": RightsAction.COMMERCIAL_CAMPAIGN,
                              "training": RightsAction.TRAIN}[mutation]
                    use = replace(use, scope=replace(self.scope, action=action))
                    if mutation == "training":
                        self.set_snapshot(replace(initial, terms=tuple(replace(term, scope=use.scope) for term in self.terms)))
                elif mutation == "missing_music":
                    self.set_snapshot(replace(initial, terms=self.terms[:-1]))
                elif mutation == "restrict_territory":
                    broad = replace(self.terms[-1], territories=frozenset({"*"}))
                    denied = replace(broad, agreement_id="territorial-veto", territories=frozenset({"FI"}),
                                     decision=Decision.DENY)
                    self.set_snapshot(replace(initial, terms=(*self.terms[:-1], broad, denied)))
                elif mutation == "territory":
                    use = replace(use, territory="US")
                elif mutation == "expiry":
                    now = NEXT
                elif mutation == "conflict":
                    self.set_snapshot(replace(initial, terms=(*self.terms, replace(self.terms[-1], revision="term-r2"))))
                elif mutation == "alternate":
                    use = replace(use, scope=replace(self.scope, rendition_revision="media-r2"))
                elif mutation == "stale_bundle":
                    use = replace(use, agreement_revision="older-agreement")
                else:
                    self.assertEqual(mutation, "none")
                verdict = self.engine.decide(use, now)
                self.assertEqual((verdict.result.value, verdict.code.value), (case["result"], case["code"]))
                self.assertEqual(verdict.authorization is not None, verdict.result is Decision.ALLOW)

    def test_explicit_scope_separates_licensee_route_and_purpose(self):
        for change in ({"licensee_id": "other-licensee"}, {"route": "/download"}, {"purpose": "sponsorship"}):
            with self.subTest(change=change):
                self.assertIs(self.engine.decide(replace(self.use, scope=replace(self.scope, **change)), NOW).code,
                              RightsReason.UNLICENSED_SCOPE)

    def test_each_requested_use_can_have_an_independent_permission(self):
        baseline = self.snapshot
        for action in (RightsAction.BROADCAST, RightsAction.COMMERCIAL_CAMPAIGN, RightsAction.EDIT,
                       RightsAction.ANALYZE, RightsAction.LICENSE):
            with self.subTest(action=action):
                scoped = replace(self.scope, action=action)
                self.set_snapshot(replace(baseline, terms=tuple(replace(term, scope=scoped) for term in self.terms)))
                self.assertIs(self.engine.decide(replace(self.use, scope=scoped), NOW).result, Decision.ALLOW)
                self.assertIs(self.engine.decide(self.use, NOW).code, RightsReason.UNLICENSED_SCOPE)

    def test_completeness_and_evidence_view(self):
        with self.assertRaises(ContractError):
            replace(self.profile, holders=self.profile.holders[:-1])
        self.set_snapshot(replace(self.snapshot, renditions=(replace(self.profile, holders=self.profile.holders[:-1],
                                                                  absent_layers=frozenset({RightsLayer.MUSIC})),),
                                  terms=self.terms[:-1]))
        self.assertIs(self.engine.decide(self.use, NOW).result, Decision.ALLOW)
        self.unavailable_evidence.add("rendition-lineage")
        self.assertIs(self.engine.decide(self.use, NOW).code, RightsReason.EVIDENCE_UNAVAILABLE)
        self.unavailable_evidence.clear()
        self.unavailable_evidence.add("evidence-visual")
        decision = self.engine.decide(self.use, NOW)
        self.assertIs(decision.code, RightsReason.EVIDENCE_UNAVAILABLE)
        exported = json.dumps(decision.to_wire())
        self.assertIn("Required permission evidence is unavailable for this use.", exported)
        self.assertNotIn("private-synthetic-locator", exported)
        self.assertNotIn('"evidence-visual"', exported)
        self.assertEqual(RightsUse.parse(json.loads(json.dumps(self.use.to_wire()))), self.use)

    def test_revocation_dispute_and_reinstatement_require_review_and_fresh_matching_term(self):
        original = self.snapshot
        withdrawn = ConsentEvent(self.holders[RightsLayer.MUSIC], 1, ConsentAction.WITHDRAW, NOW,
                                 "synthetic-owner", (evidence("withdrawal"),))
        dispute = replace(withdrawn, sequence=2, action=ConsentAction.DISPUTE, evidence=(evidence("dispute"),))
        restore = replace(withdrawn, sequence=3, action=ConsentAction.REINSTATE, reviewer_id="reviewer",
                          clears_sequence=1, replacement_revision="new-music", evidence=(evidence("reinstatement"),))
        resolve = replace(restore, sequence=4, action=ConsentAction.RESOLVE, clears_sequence=2,
                          replacement_revision=None, evidence=(evidence("resolved"),))
        pending = replace(original, generation=2, consent=(withdrawn, dispute, restore, resolve))
        self.set_snapshot(pending)
        self.assertIs(self.engine.decide(self.use, NOW).code, RightsReason.WITHDRAWN)
        self.reviewed.add(restore)
        self.assertIs(self.engine.decide(self.use, NOW).code, RightsReason.DISPUTED)
        self.reviewed.add(resolve)
        self.assertIs(self.engine.decide(self.use, NOW).code, RightsReason.REINSTATEMENT_GRANT_REQUIRED)
        replacement = replace(self.terms[-1], revision="new-music", starts_at=NOW)
        self.set_snapshot(replace(pending, generation=3, terms=(*self.terms[:-1], replacement)))
        decision = self.engine.decide(self.use, NOW)
        self.assertIs(decision.result, Decision.ALLOW)
        self.assertIn("reinstatement", {ref.evidence_id for ref in decision.citations})

    def test_later_withdrawal_cannot_be_cleared_with_old_receipt(self):
        revoked = ConsentEvent(self.holders[RightsLayer.CREATOR], 1, ConsentAction.WITHDRAW, NOW,
                               "synthetic-owner", (evidence("withdrawal"),))
        later = replace(revoked, sequence=2, effective_at=NOW + timedelta(seconds=1))
        restore = replace(later, sequence=3, action=ConsentAction.REINSTATE, reviewer_id="reviewer",
                          clears_sequence=1, replacement_revision="new-creator")
        self.reviewed.add(restore)
        self.set_snapshot(replace(self.snapshot, consent=(revoked, later, restore)))
        self.assertIs(self.engine.decide(self.use, later.effective_at).code, RightsReason.WITHDRAWN)

    def test_dependencies_block_after_schedule_review_change_and_restore(self):
        store = RightsDependencies(self.engine)
        first = self.snapshot
        self.assertIs(store.remember("published-draft", self.use, NOW).result, Decision.ALLOW)
        self.assertTrue(store.can_serve("published-draft", self.use, NOW))
        self.assertFalse(store.can_serve("published-draft", replace(self.use, territory="US"), NOW))
        self.assertFalse(store.can_serve("published-draft", self.use, NEXT))
        lowered = replace(first, terms=self.terms[:-1])  # Same generation with different fingerprint.
        self.set_snapshot(lowered)
        self.snapshot = first  # Simulate a restored historical record and an independent current head.
        self.assertIs(self.engine.decide(self.use, NOW).code, RightsReason.POLICY_STALE)
        self.assertFalse(store.can_serve("published-draft", self.use, NOW))
        self.assertEqual(store.invalidate(NOW), ("published-draft",))
        self.authority = None
        self.assertIs(self.engine.decide(self.use, NOW).code, RightsReason.AUTHORITY_UNAVAILABLE)

    def test_future_withdrawal_shortens_receipt_and_suppresses_memory_recall(self):
        stop = NOW + timedelta(minutes=10)
        event = ConsentEvent(self.holders[RightsLayer.CREATOR], 1, ConsentAction.WITHDRAW, stop,
                             "owner", (evidence("scheduled-withdrawal"),))
        self.set_snapshot(replace(self.snapshot, consent=(event,)))
        store = RightsDependencies(self.engine)
        receipt = store.remember("memory-claim", self.use, NOW)
        self.assertEqual(receipt.authorization.expires_at, stop)
        clock = [NOW]
        index = EvidenceIndex()
        self.addCleanup(index.close)
        ref = EvidenceRef("public-fixture", "source-r1", "synthetic", Visibility.PUBLIC, True)
        text = "Synthetic image available for approved embedding."
        index.upsert(ref, text)
        memory = EngineeringMemory(index, authorized=lambda _: store.can_serve("memory-claim", self.use, clock[0]),
                                   reviewer_authorized=lambda _: True)
        self.addCleanup(memory.close)
        record = Record("claim", "media", "claim", text, (EvidencePin(ref.evidence_id, ref.source_revision, digest(text)),),
                        "reviewer", NEXT)
        self.assertTrue(memory.append(record, NOW))
        self.assertEqual(memory.recall("media", "claim", NOW).records, (record,))
        clock[0] = stop
        self.assertEqual(memory.recall("media", "claim", stop).records, ())
        self.assertEqual(store.invalidate(stop), ("memory-claim",))

    def test_head_changes_during_evidence_admission_block_authorization(self):
        stale = self.snapshot
        revised = replace(stale, generation=2)

        def revoke_during_read(ref, use):
            self.authority = revised.head
            return True

        engine = RightsEngine(lambda: stale, lambda: self.authority, admit_evidence=revoke_during_read,
                              verify_consent_review=lambda _: False)
        self.assertIs(engine.decide(self.use, NOW).code, RightsReason.POLICY_STALE)

    def test_source_withdrawal_during_other_layers_needs_no_policy_revision_change(self):
        active = True

        def admit(ref, _):
            nonlocal active
            if ref.evidence_id.startswith("evidence-"):
                active = False
            return active or ref.evidence_id != "rendition-lineage"

        engine = RightsEngine(lambda: self.snapshot, lambda: self.authority, admit_evidence=admit,
                              verify_consent_review=lambda _: False)
        result = engine.decide(self.use, NOW)
        self.assertIs(result.code, RightsReason.EVIDENCE_UNAVAILABLE)
        self.assertIsNone(result.authorization)
        self.assertFalse(result.citations)
