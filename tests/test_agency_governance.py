from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest

from vjstv.agency.governance import ClaimStatus, CreatorGovernance, CreatorKind
from vjstv.agency.policy import (
    Action, AgencyDenied, AgencyPolicy, Field, PrivateRecord, Purpose, Role, Scope,
)
from vjstv.contracts import ContractError, require_version


NOW = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)
FIXTURE = Path(__file__).parent / "fixtures" / "agency" / "creator-claims.v1.json"


class CreatorGovernanceTests(unittest.TestCase):
    def setUp(self):
        fixture = json.loads(FIXTURE.read_bytes())
        require_version(fixture["schema_version"])
        self.policy = AgencyPolicy(clock=lambda: NOW)
        self.addCleanup(self.policy.close)
        self.workflows = CreatorGovernance(self.policy)
        self.tenant, self.project = fixture["tenant"], fixture["project"]
        self.artist, self.studio = fixture["subjects"].values()
        self.owner, self.competitor = fixture["claimants"].values()
        self.verifier, self.resolver = fixture["reviewers"]
        self.proof, self.rival_proof, self.appeal_proof = fixture["proof_refs"]
        self.before, self.after = fixture["private_correction"].values()
        self.fields = frozenset({Field.FEES})
        for reviewer in (self.verifier, self.resolver):
            self.workflows.provision_moderator(self.tenant, reviewer)
        self.workflows.invite(self.tenant, self.artist, self.owner, CreatorKind.ARTIST)
        self.workflows.invite(self.tenant, self.artist, self.competitor, CreatorKind.ARTIST)
        self.workflows.invite(self.tenant, self.studio, self.owner, CreatorKind.STUDIO)

    def verify(self, subject, *, actor=None, proof=None):
        claim = self.workflows.submit_claim(actor or self.owner, self.tenant, subject, proof or self.proof)
        self.workflows.assess(self.verifier, self.tenant, claim.claim_id, "assessment", supported=True)
        return self.workflows.resolve(self.resolver, self.tenant, claim.claim_id, "resolution")

    def scope(self, subject=None, fields=None):
        return Scope(self.tenant, self.project, subject or self.artist, Purpose.MATCHING,
                     fields or self.fields, NOW - timedelta(seconds=1), NOW + timedelta(hours=1))

    def configure(self, subject=None, owner=None, *, put_record=True):
        subject, owner = subject or self.artist, owner or self.owner
        scope = self.scope(subject)
        self.policy.provision_project(self.tenant, self.project, "r1")
        self.policy.provision_member(self.tenant, self.project, owner, Role.ARTIST)
        self.policy.provision_grant(owner, scope, Action.READ)
        for action in (Action.REVIEW, Action.APPROVE):
            self.policy.provision_member(self.tenant, self.project, self.resolver, Role.REVIEWER)
            self.policy.provision_grant(self.resolver, scope, action)
        self.policy.consent(owner, scope)
        if put_record:
            self.policy.store_private(PrivateRecord(self.tenant, self.project, subject, "record",
                                                   ((Field.FEES, self.before),)))

    def context(self, actor=None, *, subject=None, action=Action.READ):
        return self.policy.issue_context(
            actor or self.owner, self.tenant, self.project, subject or self.artist,
            Purpose.MATCHING, self.fields, NOW + timedelta(minutes=5), action=action,
        )

    def test_artist_and_studio_enrollment_require_independent_review(self):
        self.assertEqual(self.verify(self.artist).kind, CreatorKind.ARTIST)
        studio = self.workflows.submit_claim(self.owner, self.tenant, self.studio, self.proof)
        self.assertEqual(studio.kind, CreatorKind.STUDIO)
        self.assertEqual(self.workflows.pending_claims(self.verifier, self.tenant), (studio,))
        with self.assertRaises(AgencyDenied):
            self.workflows.pending_claims(self.verifier, "unrelated-tenant")
        with self.assertRaises(AgencyDenied):
            self.workflows.submit_claim(self.competitor, self.tenant, self.studio, self.rival_proof)
        with self.assertRaises(AgencyDenied):
            self.workflows.resolve(self.resolver, self.tenant, studio.claim_id, "early")
        self.workflows.assess(self.verifier, self.tenant, studio.claim_id, "studio-check", supported=True)
        with self.assertRaises(AgencyDenied):
            self.workflows.resolve(self.verifier, self.tenant, studio.claim_id, "self-review")
        confirmed = self.workflows.resolve(self.resolver, self.tenant, studio.claim_id, "studio-confirmed")
        self.assertEqual(confirmed.status, ClaimStatus.ACCEPTED)
        self.assertEqual(self.workflows.pending_claims(self.verifier, self.tenant), ())
        with self.assertRaises(ContractError):
            self.workflows.invite(self.tenant, self.studio, self.owner, CreatorKind.ARTIST)

    def test_conflicting_new_claims_are_human_adjudicated(self):
        first = self.workflows.submit_claim(self.owner, self.tenant, self.artist, self.proof)
        second = self.workflows.submit_claim(self.competitor, self.tenant, self.artist, self.rival_proof)
        self.workflows.assess(self.verifier, self.tenant, first.claim_id, "assessment-a", supported=True)
        with self.assertRaises(AgencyDenied):
            self.workflows.resolve(self.resolver, self.tenant, first.claim_id, "unreviewed-rival")
        self.workflows.assess(self.verifier, self.tenant, second.claim_id, "assessment-b", supported=True)
        winner = self.workflows.resolve(self.resolver, self.tenant, first.claim_id, "adjudicated")
        self.assertEqual(winner.status, ClaimStatus.ACCEPTED)
        self.assertEqual(self.workflows.submit_claim(self.competitor, self.tenant, self.artist, self.rival_proof).status,
                         ClaimStatus.CLOSED)
        self.configure()
        with self.assertRaises(AgencyDenied):
            self.policy.consent(self.competitor, self.scope())

    def test_credible_dispute_suspends_access_and_transfer_seals_old_records(self):
        self.verify(self.artist)
        self.configure()
        context = self.context()
        reference = self.policy.cache_ref(self.owner, context, "record")
        rival = self.workflows.submit_claim(self.competitor, self.tenant, self.artist, self.rival_proof)
        self.assertEqual(self.policy.reopen(self.owner, reference)[Field.FEES], self.before)
        self.workflows.assess(self.verifier, self.tenant, rival.claim_id, "verified-rival", supported=True)
        with self.assertRaises(AgencyDenied):
            self.policy.reopen(self.owner, reference)
        with self.assertRaises(AgencyDenied):
            self.context()
        self.workflows.resolve(self.resolver, self.tenant, rival.claim_id, "transfer-adjudication")
        self.configure(owner=self.competitor, put_record=False)
        new_context = self.context(self.competitor)
        with self.assertRaises(AgencyDenied):
            self.policy.read(self.competitor, new_context, "record")
        with self.policy._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM agency_retired_record").fetchone()[0], 1)

    def test_shared_studio_account_needs_a_separate_artist_mandate(self):
        self.verify(self.studio)
        self.verify(self.artist)
        self.configure(self.studio)
        self.configure(self.artist)
        self.policy.provision_member(self.tenant, self.project, "studio-manager", Role.MANAGER)
        for subject in (self.studio, self.artist):
            self.policy.provision_grant("studio-manager", self.scope(subject), Action.READ)
        self.policy.delegate(self.owner, "studio-manager", self.scope(self.studio))
        context = self.context("studio-manager", subject=self.studio)
        self.assertEqual(self.policy.read("studio-manager", context, "record")[Field.FEES], self.before)
        with self.assertRaises(AgencyDenied):
            self.context("studio-manager", subject=self.artist)

    def test_rejected_claim_can_appeal_with_new_evidence(self):
        original = self.workflows.submit_claim(self.owner, self.tenant, self.artist, self.proof)
        self.workflows.assess(self.verifier, self.tenant, original.claim_id, "rejected", supported=False)
        appeal = self.verify(self.artist, proof=self.appeal_proof)
        self.assertNotEqual(original.claim_id, appeal.claim_id)
        self.assertEqual(appeal.status, ClaimStatus.ACCEPTED)

    def test_reviewed_correction_is_private_and_invalidates_retained_projection(self):
        self.verify(self.artist)
        self.configure()
        context = self.context()
        old = self.policy.cache_ref(self.owner, context, "record")
        ticket = self.workflows.request_correction(self.owner, context, "record", Field.FEES, self.after)
        reviewer = self.context(self.resolver, action=Action.REVIEW)
        approval = self.context(self.resolver, action=Action.APPROVE)
        self.assertEqual(self.workflows.pending_corrections(self.resolver, reviewer), (ticket,))
        view = self.workflows.review_correction(self.resolver, reviewer, ticket)
        self.assertEqual((view.current_value, view.proposed_value), (self.before, self.after))
        self.assertNotIn(self.after, repr(view))
        self.workflows.decide_correction(self.resolver, approval, ticket, "accepted-private-review", accept=True)
        with self.assertRaises(AgencyDenied):
            self.policy.reopen(self.owner, old)
        self.assertEqual(self.policy.read(self.owner, self.context(), "record")[Field.FEES], self.after)
        with self.policy._transaction() as db:
            events = str([tuple(row) for row in db.execute("SELECT * FROM agency_moderation_event")])
        self.assertNotIn(self.after, events)

    def test_withdrawal_invalidates_pending_corrections_and_prevents_replay(self):
        claim = self.verify(self.artist)
        self.configure()
        context = self.context()
        correction = self.workflows.request_correction(self.owner, context, "record", Field.FEES, self.after)
        approval = self.context(self.resolver, action=Action.APPROVE)
        self.workflows.withdraw(self.owner, self.tenant, self.artist, "subject-withdrawal")
        with self.assertRaises(AgencyDenied):
            self.workflows.decide_correction(self.resolver, approval, correction, "too-late", accept=True)
        with self.assertRaises(AgencyDenied):
            self.workflows.resolve(self.resolver, self.tenant, claim.claim_id, "replayed-acceptance")
        self.verify(self.artist, proof=self.appeal_proof)
        with self.assertRaises(AgencyDenied):
            self.context()

    def test_restored_queue_cannot_disclose_to_a_revoked_moderator(self):
        from contextlib import closing
        from pathlib import Path
        import sqlite3
        from tempfile import TemporaryDirectory

        from vjstv.agency.policy import AgencyDenied, AgencyPolicy

        tenant = "synthetic-tenant"
        live = {}
        with TemporaryDirectory() as root:
            directory = Path(root)
            copied = directory / "restored.sqlite"
            with closing(AgencyPolicy(directory / "live.sqlite", clock=lambda: NOW, current_head=live.get)) as authority:
                workflow = CreatorGovernance(authority)
                workflow.provision_moderator(tenant, "reviewer")
                workflow.invite(tenant, "artist", "candidate", CreatorKind.ARTIST)
                live[tenant] = authority.checkpoint(tenant)
                claim = workflow.submit_claim("candidate", tenant, "artist", "synthetic-proof")
                self.assertEqual(workflow.pending_claims("reviewer", tenant), (claim,))
                copied.touch(mode=0o600)
                with closing(sqlite3.connect(copied)) as restored:
                    authority._db.backup(restored)
                workflow.provision_moderator(tenant, "reviewer", enabled=False)
                live[tenant] = authority.checkpoint(tenant)
            with closing(AgencyPolicy(copied, clock=lambda: NOW, current_head=live.get)) as restored:
                workflow = CreatorGovernance(restored)
                with self.assertRaises(AgencyDenied):
                    workflow.pending_claims("reviewer", tenant)
                with self.assertRaises(AgencyDenied):
                    workflow.assess("reviewer", tenant, claim.claim_id, "stale-review", supported=True)
