from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from vjstv.agency.policy import (
    Action, AgencyContext, AgencyDenied, AgencyPolicy, Field, PrivateRecord, Purpose, Role, Scope,
)
from vjstv.agency.proposals import ProposalQueue, ProposalRequest
from vjstv.contracts import ContractError, Decision


NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
FIXTURE = Path(__file__).parent / "fixtures" / "agency" / "scoped-access.v1.json"


class AgencyPolicyTests(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.policy = AgencyPolicy(clock=lambda: self.now)
        self.addCleanup(self.policy.close)
        self.queue = ProposalQueue(self.policy)
        self.fixture = json.loads(FIXTURE.read_bytes())
        self.fields = frozenset(Field)
        self.policy.admit_verified_subject("agency", "artist-a", "owner")
        self.policy.admit_verified_subject("agency", "artist-b", "studio-owner")
        self.policy.admit_verified_subject("other-agency", "artist-a", "other-owner")
        for tenant, project, subject, owner in (
            ("agency", "project-a", "artist-a", "owner"),
            ("agency", "project-b", "artist-a", "owner"),
            ("agency", "project-a", "artist-b", "studio-owner"),
            ("other-agency", "project-a", "artist-a", "other-owner"),
        ):
            self.policy.provision_project(tenant, project, "brief-r1")
            self.policy.provision_member(tenant, project, owner, Role.ARTIST)
            for purpose in Purpose:
                self.policy.consent(owner, self.scope(tenant, project, subject, purpose))
            fields = self.fixture["private_values"] | {"brief": self.fixture["untrusted_brief"]}
            self.policy.store_private(PrivateRecord(
                tenant, project, subject, "record", tuple((Field(key), value) for key, value in fields.items())
            ))
        self.policy.provision_member("agency", "project-a", "manager", Role.MANAGER)
        self.policy.provision_member("agency", "project-a", "client", Role.CLIENT)
        self.policy.provision_member("agency", "project-a", "sponsor", Role.SPONSOR)
        self.policy.provision_member("agency", "project-a", "reviewer", Role.REVIEWER)
        self.policy.delegate("owner", "manager", self.scope(fields=self.fields - {Field.CONTACT}))
        for actor, actions, purpose in (
            ("manager", (Action.READ, Action.DRAFT, Action.SHORTLIST), Purpose.MATCHING),
            ("client", (Action.READ, Action.DRAFT), Purpose.MATCHING),
            ("sponsor", (Action.READ,), Purpose.PARTNERSHIP),
            ("reviewer", (Action.APPROVE, Action.REVIEW), Purpose.MATCHING),
            ("owner", (Action.READ, Action.EXPORT), Purpose.PRIVACY),
        ):
            for action in actions:
                self.policy.provision_grant(actor, self.scope(purpose=purpose), action)

    def scope(self, tenant="agency", project="project-a", subject="artist-a",
              purpose=Purpose.MATCHING, fields=None):
        return Scope(tenant, project, subject, purpose, fields or self.fields,
                     NOW - timedelta(seconds=1), NOW + timedelta(hours=1))

    def context(self, actor="manager", project="project-a", subject="artist-a",
                purpose=Purpose.MATCHING, fields=frozenset({Field.FEES}), action=Action.READ,
                tenant="agency"):
        return self.policy.issue_context(
            actor, tenant, project, subject, purpose, fields, NOW + timedelta(minutes=10), action=action,
        )

    def test_exact_tenant_project_subject_principal_and_record_are_required(self):
        context = self.context()
        self.assertEqual(self.policy.read("manager", context, "record")[Field.FEES], "synthetic-private-fees")
        for other in (
            replace(context, project_id="project-b"), replace(context, tenant_id="other-agency"),
            replace(context, subject_id="artist-b"), replace(context, context_id="guessed"),
        ):
            with self.assertRaisesRegex(AgencyDenied, "^agency resource unavailable$"):
                self.policy.read("manager", other, "record")
        with self.assertRaises(AgencyDenied):
            self.policy.read("client", context, "record")
        with self.assertRaises(AgencyDenied):
            self.policy.read("manager", context, "guessed-record")

    def test_fields_and_roles_are_independently_restricted(self):
        with self.assertRaises(AgencyDenied):
            self.context(actor="client")
        for field in (Field.FEES, Field.CONTACT, Field.AVAILABILITY, Field.PREFERENCES, Field.BRIEF):
            with self.subTest(field=field), self.assertRaises(AgencyDenied):
                self.context(actor="sponsor", purpose=Purpose.PARTNERSHIP, fields=frozenset({field}))
        context = self.context(actor="sponsor", purpose=Purpose.PARTNERSHIP, fields=frozenset({Field.FIT}))
        self.assertEqual(set(self.policy.read("sponsor", context, "record")), {Field.FIT})
        client = self.context(actor="client", fields=frozenset({Field.BRIEF}))
        self.assertEqual(self.policy.read("client", client, "record")[Field.BRIEF],
                         self.fixture["untrusted_brief"])

    def test_context_is_bounded_to_fields_and_action_even_with_additional_grants(self):
        scope = frozenset({Field.AVAILABILITY})
        context = self.context(fields=scope)
        self.assertEqual(self.policy.authorize("manager", context, Action.DRAFT).result, Decision.DENY)
        self.assertEqual(self.policy.authorize("manager", replace(context, field_scope=self.fields),
                                               Action.READ).result, Decision.DENY)
        self.assertEqual(AgencyContext.parse(context.to_wire()), context)
        with self.assertRaises(ContractError):
            AgencyContext.parse(context.to_wire() | {"tool_override": "approve"})
        with self.assertRaises(ContractError):
            ProposalRequest(context, Action.APPROVE, "record")

    def test_candidate_search_fences_scope_and_discards_results_when_context_expires(self):
        self.policy.store_private(PrivateRecord("agency", "project-b", "artist-a", "other-client-ref",
                                                ((Field.FEES, "not-visible"),)))
        self.policy.store_private(PrivateRecord("agency", "project-a", "artist-b", "other-subject-ref",
                                                ((Field.FEES, "not-visible"),)))
        with self.assertRaises(AgencyDenied):
            self.policy.search("manager", self.context())
        shortlist = self.context(action=Action.SHORTLIST)
        self.assertEqual(self.policy.search("manager", shortlist), ("record",))
        ticks = iter([NOW, shortlist.expires_at])
        self.policy._clock = lambda: next(ticks)
        with self.assertRaises(AgencyDenied):
            self.policy.search("manager", shortlist)

    def test_mandate_is_exact_and_expires_before_context(self):
        brief_window = replace(self.scope(), expires_at=NOW + timedelta(seconds=2))
        self.policy.delegate("owner", "manager", brief_window)
        context = self.context()
        self.now = NOW + timedelta(seconds=2)
        with self.assertRaises(AgencyDenied):
            self.policy.read("manager", context, "record")
        self.policy.provision_grant("manager", self.scope(subject="artist-b"), Action.READ)
        with self.assertRaises(AgencyDenied):
            self.context(subject="artist-b")
        with self.assertRaises(AgencyDenied):
            self.policy.delegate("manager", "client", self.scope())

    def test_recheck_at_disclosure_fails_when_expiry_changes_during_read(self):
        context = self.context()
        ticks = iter([NOW, context.expires_at])
        self.policy._clock = lambda: next(ticks)
        with self.assertRaises(AgencyDenied):
            self.policy.read("manager", context, "record")

    def test_revocation_invalidates_drafts_cache_and_export(self):
        private = self.context(fields=frozenset({Field.FEES}))
        cached = self.policy.cache_ref("manager", private, "record")
        author = self.context(action=Action.DRAFT)
        proposal = self.queue.generate("manager", ProposalRequest(author, Action.DRAFT, "record"))
        review = self.context(actor="reviewer", action=Action.APPROVE)
        export = self.context(actor="owner", purpose=Purpose.PRIVACY, action=Action.EXPORT)
        self.assertEqual(set(self.policy.export("owner", export, "record")), {Field.FEES})
        self.policy.revoke("owner", self.scope(), delegate="manager")
        with self.assertRaises(AgencyDenied):
            self.policy.reopen("manager", cached)
        with self.assertRaises(AgencyDenied):
            self.queue.approve("reviewer", review, proposal.proposal_id, proposal.digest)
        self.policy.revoke("owner", self.scope(purpose=Purpose.PRIVACY))
        with self.assertRaises(AgencyDenied):
            self.policy.export("owner", export, "record")
        self.policy.consent("owner", self.scope(purpose=Purpose.PRIVACY))
        with self.assertRaises(AgencyDenied):
            self.context(actor="owner", purpose=Purpose.PRIVACY, action=Action.EXPORT)

    def test_prompt_text_remains_data_and_approval_is_review_scoped(self):
        fields = frozenset({Field.BRIEF})
        actor = self.context(actor="client", fields=fields, action=Action.DRAFT)
        request = ProposalRequest(actor, Action.DRAFT, "record")
        self.assertEqual(ProposalRequest.parse(request.to_wire()), request)
        receipt = self.queue.generate("client", request)
        reviewer = self.context(actor="reviewer", fields=fields, action=Action.REVIEW)
        approval = self.context(actor="reviewer", fields=fields, action=Action.APPROVE)
        view = self.queue.review("reviewer", reviewer, receipt.proposal_id)
        self.assertEqual(view.record_id, "record")
        for value in (request.to_wire(), receipt.to_wire(), repr(view)):
            self.assertNotIn(self.fixture["untrusted_brief"], str(value))
        with self.assertRaises(AgencyDenied):
            self.queue.approve("client", actor, receipt.proposal_id, receipt.digest)
        with self.assertRaises(AgencyDenied):
            self.queue.approve("reviewer", approval, receipt.proposal_id, "tampered")
        approved = self.queue.approve("reviewer", approval, receipt.proposal_id, receipt.digest)
        self.assertEqual(self.queue.approve("reviewer", approval, receipt.proposal_id, receipt.digest), approved)
        self.assertEqual(self.queue.review("reviewer", reviewer, receipt.proposal_id).receipt, approved)
        with self.policy._transaction() as db:
            audit = str([tuple(row) for row in db.execute("SELECT * FROM agency_audit")])
        self.assertNotIn(self.fixture["untrusted_brief"], audit)
        self.assertNotIn("synthetic-private-fees", audit)

    def test_changed_project_invalidates_cached_approval(self):
        author = self.context(action=Action.DRAFT)
        proposal = self.queue.generate("manager", ProposalRequest(author, Action.DRAFT, "record"))
        self.policy.provision_project("agency", "project-a", "brief-r2")
        review = self.context(actor="reviewer", action=Action.REVIEW)
        with self.assertRaises(AgencyDenied):
            self.queue.review("reviewer", review, proposal.proposal_id)

    def test_reopened_database_rejects_contexts_from_previous_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private.sqlite"
            policy = AgencyPolicy(path, clock=lambda: NOW)
            policy.provision_project("agency", "project-a", "r1")
            policy.provision_member("agency", "project-a", "owner", Role.ARTIST)
            policy.admit_verified_subject("agency", "artist-a", "owner")
            policy.consent("owner", self.scope())
            policy.provision_grant("owner", self.scope(), Action.READ)
            policy.store_private(PrivateRecord("agency", "project-a", "artist-a", "ref",
                                               ((Field.FIT, "fixture"),)))
            context = policy.issue_context("owner", "agency", "project-a", "artist-a", Purpose.MATCHING,
                                           frozenset({Field.FIT}), NOW + timedelta(minutes=1),
                                           action=Action.READ)
            ref = policy.cache_ref("owner", context, "ref")
            policy.close()
            reopened = AgencyPolicy(path, clock=lambda: NOW)
            try:
                with self.assertRaises(AgencyDenied):
                    reopened.reopen("owner", ref)
            finally:
                reopened.close()

    def test_privacy_scope_cannot_export_or_read_a_client_brief(self):
        for action in (Action.EXPORT, Action.READ):
            with self.subTest(action=action), self.assertRaises(AgencyDenied):
                self.context(actor="owner", purpose=Purpose.PRIVACY, fields=frozenset({Field.BRIEF}), action=action)
        consent = self.scope(purpose=Purpose.PRIVACY)
        self.policy.provision_grant("client", consent, Action.EXPORT)
        self.policy.provision_grant("sponsor", consent, Action.EXPORT)
        for actor in ("client", "sponsor"):
            with self.subTest(actor=actor), self.assertRaises(AgencyDenied):
                self.context(actor=actor, purpose=Purpose.PRIVACY, action=Action.EXPORT)
        client = self.context(actor="client", fields=frozenset({Field.BRIEF}))
        self.assertIn(Field.BRIEF, self.policy.read("client", client, "record"))

    def test_independent_head_blocks_pre_withdrawal_backup_and_equal_counter_fork(self):
        from contextlib import closing
        import sqlite3

        from vjstv.agency.policy import AgencyPolicyHead

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private.sqlite"
            backup = Path(directory) / "backup.sqlite"
            live = {}
            with closing(AgencyPolicy(path, clock=lambda: NOW, current_head=live.get)) as authority:
                subject, project, tenant = "artist-a", "project-a", "agency"
                authority.provision_project(tenant, project, "r1")
                authority.provision_member(tenant, project, "owner", Role.ARTIST)
                authority.admit_verified_subject(tenant, subject, "owner")
                scope = self.scope(purpose=Purpose.PRIVACY, fields=frozenset({Field.CONTACT}))
                live[tenant] = authority.checkpoint(tenant)
                authority.consent("owner", scope)
                authority.provision_grant("owner", scope, Action.EXPORT)
                authority.store_private(PrivateRecord(tenant, project, subject, "ref",
                                                      ((Field.CONTACT, "synthetic-contact"),)))
                checkpoint = authority.checkpoint(tenant)
                live[tenant] = AgencyPolicyHead.parse(checkpoint.to_wire())

                def export_context(policy):
                    return policy.issue_context("owner", tenant, project, subject, Purpose.PRIVACY,
                                                frozenset({Field.CONTACT}), NOW + timedelta(minutes=1),
                                                action=Action.EXPORT)

                context = export_context(authority)
                self.assertEqual(authority.export("owner", context, "ref"), {Field.CONTACT: "synthetic-contact"})
                backup.touch(mode=0o600)
                with closing(sqlite3.connect(backup)) as target:
                    authority._db.backup(target)
                authority.revoke("owner", scope)
                with self.assertRaises(AgencyDenied):
                    authority.export("owner", context, "ref")
                live[tenant] = authority.checkpoint(tenant)

                with self.assertRaisesRegex(ContractError, "current policy authority"):
                    AgencyPolicy(backup, clock=lambda: NOW)
                with closing(AgencyPolicy(backup, clock=lambda: NOW, current_head=live.get)) as restored:
                    with self.assertRaises(AgencyDenied):
                        export_context(restored)
                    restored.provision_project(tenant, project, "forked-r2")
                    self.assertEqual(restored.checkpoint(tenant).revision, live[tenant].revision)
                    self.assertNotEqual(restored.checkpoint(tenant).snapshot_id, live[tenant].snapshot_id)
                    with self.assertRaises(AgencyDenied):
                        export_context(restored)
