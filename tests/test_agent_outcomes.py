from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest

from vjstv.agency.agent_contracts import Scope
from vjstv.agency.outcome_adapters import project_completion
from vjstv.agency.outcomes import (
    Access, ArtistResponse, ClientDecision, Completion, Exposure, Feedback, OutcomeStore, PreferenceReview, Reason,
    Satisfaction,
)
from vjstv.agency.outcome_replay import evaluate, split
from vjstv.contracts import ContractError, EvidenceRef, Visibility


NOW = datetime(2027, 2, 1, tzinfo=timezone.utc)
SCOPE = Scope("fixture-agency", "matching-scope", "brief-r1", "reviewed-outcome-policy")
RECORDER = "synthetic-analyst"
REVIEWER = "outcome-reviewer"
FIXTURE = Path(__file__).with_name("fixtures") / "agency" / "reviewed-outcomes.v1.json"


def proof(key):
    return EvidenceRef(key, "fixture-r1", "synthetic/matching-evaluation", Visibility.PRIVATE, True)


def exposure(key, *, group="test-slate", rank=1, old=False, score=40, fit=80, cold=False):
    at = NOW - timedelta(days=16 if old else 4)
    return Exposure(key, SCOPE, group, f"artist-{key}", f"org-{group}", f"edition-{group}", f"campaign-{group}",
                    "fixture-ranking-v1", True, at, at if rank is not None else None, rank, False, cold, False,
                    at - timedelta(days=1), score, fit, NOW + timedelta(days=7), proof(key), f"project-{group}")


def reviewed(row, *, disposition="positive", revision=1):
    values = {
        "positive": (ArtistResponse.INTERESTED, ClientDecision.SELECTED, Completion.COMPLETE,
                     Satisfaction.POSITIVE, Reason.UNKNOWN),
        "creative_rejection": (ArtistResponse.DECLINED, ClientDecision.UNKNOWN, Completion.UNKNOWN,
                               Satisfaction.UNKNOWN, Reason.CREATIVE_FIT),
        "budget": (ArtistResponse.INTERESTED, ClientDecision.DECLINED, Completion.UNKNOWN,
                   Satisfaction.UNKNOWN, Reason.BUDGET),
        "unanswered": (ArtistResponse.UNANSWERED, ClientDecision.UNKNOWN, Completion.UNKNOWN,
                       Satisfaction.UNKNOWN, Reason.UNKNOWN),
        "cancelled": (ArtistResponse.INTERESTED, ClientDecision.SELECTED, Completion.CANCELLED,
                      Satisfaction.UNKNOWN, Reason.CLIENT_CANCELLED),
    }[disposition]
    at = row.eligible_at + timedelta(hours=5)
    return Feedback(f"review-{row.id}-{revision}", row.id, revision, RECORDER, REVIEWER, at, at + timedelta(hours=1),
                    *values, False, proof(f"signoff-{row.id}-{revision}"),
                    proof(f"accepted-{row.id}") if disposition == "positive" else None)


class OutcomeFixture:
    def __init__(self):
        self.now = NOW
        self.external_withdrawal = set()
        self.missing = set()
        self.allowed_review = True
        self.store = OutcomeStore(
            authorize=lambda actor, scope, access: scope == SCOPE and (
                actor == REVIEWER and access is Access.REVIEW_OUTCOME
                or actor == RECORDER and access in {Access.EVALUATE, Access.RECORD_EXPOSURE, Access.WITHDRAW}
            ),
            evidence_current=lambda _, ref: ref.evidence_id not in self.missing,
            verify_review=lambda _, row, feedback: self.allowed_review and feedback.evidence.evidence_id ==
            f"signoff-{row.id}-{feedback.revision}",
            withdrawn=lambda _, row: row.id in self.external_withdrawal,
            clock=lambda: self.now,
            verify_completion=lambda _, row, feedback: feedback.completion_evidence.evidence_id == f"accepted-{row.id}",
        )

    def add(self, row, review=None):
        self.store.record(RECORDER, row)
        if review is not None:
            self.store.review(REVIEWER, SCOPE, review)

    def data(self, at=NOW):
        return self.store.rebuild(RECORDER, (SCOPE,), as_of=at)


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        self.f = OutcomeFixture()
        self.addCleanup(self.f.store.close)

    def test_unshown_unanswered_cancelled_and_budget_are_unknown(self):
        for index, (key, rank, disposition) in enumerate((
            ("unshown", None, "creative_rejection"), ("unanswered", 1, "unanswered"), ("budget-fit", 2, "budget"),
            ("cancelled", 3, "cancelled"), ("reviewed-creative", 4, "creative_rejection"), ("finished", 5, "positive")
        )):
            row = exposure(key, rank=rank)
            self.f.add(row, reviewed(row, disposition=disposition))
        labels = {row.exposure.id: row.label for row in self.f.data().examples}
        self.assertEqual(labels, {"budget-fit": None, "cancelled": None, "finished": True,
                                  "reviewed-creative": False, "unanswered": None, "unshown": None})

    def test_dispute_paid_and_post_decision_features_are_excluded(self):
        row = exposure("future-feature")
        future = replace(row, feature_available_at=row.eligible_at + timedelta(seconds=1))
        paid = replace(exposure("paid", rank=2), paid_placement=True)
        dispute = exposure("disputed", rank=3)
        self.f.add(future, reviewed(future))
        self.f.add(paid, reviewed(paid))
        self.f.add(dispute, replace(reviewed(dispute), disputed=True))
        data = self.f.data()
        self.assertEqual(dict(data.exclusions), {"disputed_review": 1, "paid_placement_excluded": 1,
                                                "post_decision_features": 1})
        self.assertEqual([(row.exposure.id, row.label) for row in data.examples], [("disputed", None)])

    def test_completion_and_artist_preference_require_current_separate_evidence(self):
        row = exposure("finished")
        self.f.add(row)
        completion = reviewed(row)
        with self.assertRaises(PermissionError):
            self.f.store.review(REVIEWER, SCOPE, replace(completion, completion_evidence=None))
        with self.assertRaises(PermissionError):
            self.f.store.review(REVIEWER, SCOPE, replace(completion, completion_evidence=proof("unrelated-project")))
        original = replace(completion, preference=PreferenceReview("format", "projection", "prefer", proof("artist-v1")))
        self.f.store.review(REVIEWER, SCOPE, original)
        corrected = replace(reviewed(row, revision=2), preference=PreferenceReview(
            "format", "projection", "avoid", proof("artist-v2")
        ))
        self.f.store.review(REVIEWER, SCOPE, corrected)
        latest, = self.f.data().examples
        self.assertTrue(latest.label)
        self.assertEqual(latest.feedback.preference.position, "avoid")
        self.f.missing.add("accepted-finished")
        self.assertIsNone(self.f.data().examples[0].label)
        self.f.missing.clear()
        self.f.missing.add("artist-v2")
        self.assertIsNone(self.f.data().examples[0].feedback)

    def test_completion_adapter_uses_final_acceptance_and_live_delivery_evidence(self):
        from test_agency_projects import Fixture as JournalFixture, SCOPE as PROJECT_SCOPE, Step

        fixture = JournalFixture()
        self.addCleanup(fixture.journal.close)
        fixture.production()
        for owner, milestone in (("artist-a", "rehearsal"), ("artist-b", "installation")):
            fixture.event(Step.DELIVER, owner, target=milestone)
            accepted = fixture.event(Step.ACCEPT, "client", target=milestone)
        final = fixture.event(Step.FINAL_ACCEPT, "client")
        verify = project_completion(fixture.journal, lambda *_: "manager")
        scope = Scope(PROJECT_SCOPE.tenant, PROJECT_SCOPE.project, "fixture-v1", "fixture-policy")
        sample = replace(exposure("delivery"), scope=scope, project=PROJECT_SCOPE.project, artist="artist-a")
        feedback = replace(reviewed(sample), reviewed_at=NOW + timedelta(hours=1), completion_evidence=final.evidence)
        self.assertTrue(verify(scope, sample, feedback))
        self.assertFalse(verify(replace(scope, revision="stale-brief"), sample, feedback))
        fixture.withdrawn.add(accepted.evidence.evidence_id)
        self.assertFalse(verify(scope, sample, feedback))

    def test_authority_withdrawal_rebuilds_artifact_and_retention_applies(self):
        first, second = exposure("first"), exposure("second", rank=2)
        self.f.add(first, reviewed(first))
        self.f.add(second, reviewed(second))
        baseline = self.f.data()
        self.f.store.withdraw(RECORDER, SCOPE, first.id, proof("owner-withdrawal"))
        after = self.f.data()
        self.assertNotEqual(baseline.fingerprint, after.fingerprint)
        self.assertEqual([row.exposure.id for row in after.examples], ["second"])
        self.assertEqual(after.fingerprint, self.f.data().fingerprint)
        self.f.external_withdrawal.add(second.id)
        self.assertEqual(self.f.data().examples, ())
        self.f.external_withdrawal.clear()
        self.f.now = second.retain_until
        self.assertEqual(self.f.data().examples, ())

    def test_conflicting_feedback_and_scope_never_inherit_grants(self):
        row = exposure("idempotent")
        feedback = reviewed(row)
        self.f.add(row, feedback)
        self.f.add(row, feedback)
        with self.assertRaises(ContractError):
            self.f.store.review(REVIEWER, SCOPE, replace(feedback, reason=Reason.BUDGET))
        with self.assertRaises(ContractError):
            dupe = replace(exposure("duplicate"), artist=row.artist, shown_rank=2)
            self.f.add(dupe)
        with self.assertRaises(PermissionError):
            self.f.store.rebuild(RECORDER, (replace(SCOPE, tenant="different"),), as_of=NOW)
        self.f.allowed_review = False
        self.assertIsNone(self.f.data().examples[0].label)

    def test_point_in_time_split_rejects_identity_overlap_and_later_reviews(self):
        earlier = exposure("previous", group="calibration", old=True)
        later = replace(exposure("recent", group="holdout"), artist=earlier.artist)
        self.f.add(earlier, reviewed(earlier))
        self.f.add(later, reviewed(later))
        with self.assertRaisesRegex(ContractError, "leaks across"):
            split(self.f.data(), NOW - timedelta(days=10))

    def test_calibration_review_was_available_at_split_time(self):
        older = exposure("earlier", group="calibration", old=True)
        cutoff = NOW - timedelta(days=10)
        self.f.add(older, replace(reviewed(older), reviewed_at=cutoff + timedelta(seconds=1)))
        with self.assertRaisesRegex(ContractError, "reviews must have been available"):
            split(self.f.data(), cutoff)

    def test_split_rejects_a_shared_project_across_distinct_slates(self):
        earlier = exposure("previous", group="calibration", old=True)
        later = replace(exposure("recent", group="holdout"), project=earlier.project)
        self.f.add(earlier, reviewed(earlier))
        self.f.add(later, reviewed(later))
        with self.assertRaisesRegex(ContractError, "project.*leaks across"):
            split(self.f.data(), NOW - timedelta(days=10))

    def test_synthetic_point_in_time_replay_measures_only_reviewed_labels(self):
        raw = json.loads(FIXTURE.read_text())
        exposures = {body["id"]: Exposure.parse(body) for body in raw["exposures"]}
        for exposure_id, row in exposures.items():
            body = next((item for item in raw["feedback"] if item["exposure_id"] == exposure_id), None)
            self.f.add(row, Feedback.parse(body) if body else None)
        report = evaluate(self.f.data(), datetime.fromisoformat(raw["cutoff"]))
        expected = raw["expected"]
        self.assertEqual(report["calibration_labels"], expected["calibration_labels"])
        self.assertEqual(report["holdout_labels"], expected["holdout_labels"])
        self.assertEqual(report["coverage"]["unshown"], expected["unshown"])
        self.assertGreater(report["verified_fit_rerank"]["ndcg_at_5"], report["baseline_retrieval"]["ndcg_at_5"])
        self.assertEqual(report["learned_reranker"], "NOT_EXECUTED")
        self.assertEqual(report["release_decision"], "independent_review_required")
