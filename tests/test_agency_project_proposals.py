from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import unittest

from test_agency_projects import Fixture, MATERIAL, NOW, SCOPE, proof
from vjstv.agency.project_proposals import (
    ArtistShare, Deliverable, DeliverableFee, Fee, ProjectProposals, Proposal, digest, manager_checklist,
)
from vjstv.agency.projects import ProjectConflict, ProjectDenied, Scope, Stage, Step
from vjstv.contracts import ContractError


FIXTURE = Path(__file__).with_name("fixtures") / "agency" / "project-proposal.v1.json"


def baseline():
    return Proposal(
        SCOPE, 1, "fixture-v1", MATERIAL["shortlist"], MATERIAL["availability"], NOW.date(),
        (DeliverableFee("rehearsal", Deliverable.REHEARSAL,
                        Fee("EUR", 90_000, 10_000, 6_000, 2_500, 3_000, (ArtistShare("artist-a", 40_005, 1500),))),
         DeliverableFee("installation", Deliverable.INSTALLATION,
                        Fee("USD", 130_000, 9_000, 12_000, 8_000, 5_000, (ArtistShare("artist-b", 75_000, 900),)))),
        (Fee("USD", 8_000, 0, 0, 0, 0, (ArtistShare("artist-b", 6_000, 0),)),),
        proof("private-costs"), proof("client-safe-brief"),
    )


class ProposalTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.journal.close)
        self.available = True
        self.store = {}
        self.service = ProjectProposals(self.f.journal, lookup=lambda _, pin: self.store.get(pin),
                                        draft_ready=lambda *_: self.available)

    def draft(self, proposal):
        f = self.f
        f.lead()
        f.event(Step.SHORTLIST, artifact=MATERIAL["shortlist"])
        f.event(Step.AVAILABILITY, artifact=MATERIAL["availability"], valid_until=NOW + timedelta(hours=12))
        self.store[proposal.digest] = proposal
        receipt = self.service.record_draft(SCOPE, "manager", "commercial-draft", f.rev, f.seq, proposal.digest)
        f.seq = receipt.sequence
        return receipt

    def start(self, proposal):
        receipt = self.service.start_production(SCOPE, "manager", "record-production", self.f.rev, self.f.seq,
                                                proposal.digest, proof("production-review"))
        self.f.seq = receipt.sequence
        return receipt

    def test_synthetic_proposal_roundtrip_private_and_client_views(self):
        proposal = Proposal.parse(json.loads(FIXTURE.read_text()))
        self.assertEqual(proposal, baseline())
        self.draft(proposal)
        with self.assertRaises(ProjectDenied):
            self.service.client_draft(SCOPE, "client")
        self.f.event(Step.INTERNAL_REVIEW, "reviewer", artifact=proposal.digest)
        private = self.service.internal_estimate(SCOPE, "manager")
        client = self.service.client_draft(SCOPE, "client")
        self.assertEqual(client["estimated_total"], [{"currency": "EUR", "minor_units": 90_000},
                                                      {"currency": "USD", "minor_units": 130_000}])
        self.assertEqual(private["artists"][0]["commission_minor"], 6001)
        self.assertEqual(private["artists"][0]["net_minor"], 34004)
        self.assertEqual(private["totals"][0]["contribution_minor"], 34496)
        rendered = json.dumps(client)
        for secret in ("artist-a", "artist-b", "private-costs", "6001", "34004", "commission", "owner", "signal-test"):
            self.assertNotIn(secret, rendered)
        self.assertEqual(client["citations"], [{"evidence_id": "client-safe-brief", "source_revision": "fixture-v1"}])
        with self.assertRaises(ProjectDenied):
            self.service.client_draft(Scope("other", "facade"), "client")
        with self.assertRaises(ProjectDenied):
            self.service.internal_estimate(SCOPE, "client")
        self.f.withdrawn.add("client-safe-brief")
        with self.assertRaises(ProjectDenied):
            self.service.client_draft(SCOPE, "client")

    def test_unknown_terms_per_currency_and_negative_contribution(self):
        proposal = baseline()
        first, second = proposal.fees
        changed = replace(proposal, fees=(replace(first, fee=replace(first.fee, crew=None)),
                                          replace(second, fee=replace(second.fee, client_charge=1))))
        self.draft(changed)
        self.f.review(changed.digest)
        estimate = self.service.internal_estimate(SCOPE, "manager")
        self.assertEqual(estimate["review"], ["unknown_terms:EUR", "negative_contribution:USD"])
        self.assertIsNone(estimate["totals"][0]["contribution_minor"])
        self.assertLess(estimate["totals"][1]["contribution_minor"], 0)
        with self.assertRaises(ProjectDenied):
            self.service.client_draft(SCOPE, "client")
        with self.assertRaises(ProjectDenied):
            self.start(changed)
        with self.assertRaises(ContractError):
            replace(proposal, fees=(first, first))
        with self.assertRaises(ContractError):
            replace(second.fee, client_charge=1.5)

    def test_readiness_changes_and_approval_evidence_withdrawal_block_draft(self):
        proposal = baseline()
        self.draft(proposal)
        self.f.review(proposal.digest)
        self.available = False
        with self.assertRaises(ProjectDenied):
            self.service.client_draft(SCOPE, "client")
        with self.assertRaises(ProjectDenied):
            self.start(proposal)
        self.available = True
        self.f.withdrawn.add("record-9")
        with self.assertRaises(ProjectDenied):
            self.service.client_draft(SCOPE, "client")

    def test_partial_cancellation_uses_accepted_baseline_and_latest_approved_terms(self):
        proposal = baseline()
        self.draft(proposal)
        self.f.review(proposal.digest)
        self.start(proposal)
        self.f.event(Step.DELIVER, "artist-a", target="rehearsal")
        self.f.event(Step.ACCEPT, "client", target="rehearsal")
        timeline = manager_checklist(self.f.journal, SCOPE, "manager")["timeline"]
        self.assertEqual([(row["status"], row["reminder"]) for row in timeline],
                         [("accepted", None), ("pending", None)])
        original = self.f.journal.read(SCOPE, "manager").plan
        revised = replace(original, brief=proof("brief", "fixture-v2"),
                          milestones=(original.milestones[0],
                                      replace(original.milestones[1], due_at=NOW + timedelta(days=6))))
        self.f.event(Step.REVISE, plan=revised, target="dates-postponed")
        self.f.event(Step.SHORTLIST, artifact=MATERIAL["shortlist"])
        self.f.event(Step.AVAILABILITY, artifact=MATERIAL["availability"], valid_until=NOW + timedelta(hours=12))
        pending = replace(proposal, revision=2, brief_revision="fixture-v2", fees=(proposal.fees[1],),
                          cancellation=(Fee("USD", 800_000, 0, 0, 0, 0, ()),))
        self.store[pending.digest] = pending
        op = self.service.record_draft(SCOPE, "manager", "new-draft", self.f.rev, self.f.seq, pending.digest)
        self.f.seq = op.sequence
        self.f.event(Step.CANCEL, target="festival-cancelled")
        settlement = self.service.settlement(SCOPE, "manager", NOW.date())
        self.assertEqual(settlement["accepted_milestones"], ["rehearsal"])
        self.assertEqual([(row["currency"], row["client_charge_minor"]) for row in settlement["totals"]],
                         [("EUR", 90_000), ("USD", 8_000)])
        self.assertEqual(settlement["artists"][1]["net_minor"], 6_000)
        receipt = self.service.record_reconciliation(SCOPE, "manager", "reconcile", self.f.rev, self.f.seq, NOW.date(),
                                                     proof("settlement-review"))
        self.assertEqual(receipt.operation.artifact, digest(settlement))
        self.f.seq = receipt.sequence
        self.f.event(Step.ARCHIVE)
        self.assertEqual(self.f.journal.read(SCOPE, "manager").stage, Stage.ARCHIVED)

    def test_proposal_binding_and_no_unknown_as_zero_after_cancellation(self):
        f = self.f
        proposal = baseline()
        changed = replace(proposal, availability_digest="9" * 64)
        with self.assertRaises(ProjectConflict):
            self.draft(changed)
        f.event(Step.CANCEL, target="withdrawn")
        settlement = self.service.settlement(SCOPE, "manager", NOW.date())
        self.assertEqual(settlement["review"], ["no_committed_cancellation_terms"])
        self.assertEqual(settlement["totals"], [])
