from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest

from vjstv.contracts import ContractError, Decision, EvidenceRef, Visibility
from vjstv.partnerships.brand_adapters import normalized_intake, public_research
from vjstv.drive import AdmissionRegister, FakeDrive, ResearchRecord, RightsState
from vjstv.partnerships.brands import (
    Access, AgencyMandate, Brand, CampaignBrief, Catalogue, Company, Fit, Format, Intent, Objective,
    OrganizationKind, Programme, ProspectEvidence, Prospects, Scope, Window,
)


NOW = datetime(2027, 2, 1, tzinfo=timezone.utc)
SCOPE = Scope("synthetic-vjstv", "partnership-reviewer")
FIT = Fit(Objective.EVENT_UNDERWRITING, Format.SPONSORED_PERFORMANCE, "FR", ("av-audience",), ("mapping",))


def proof(key, *, private=False):
    return EvidenceRef(key, "fixture-r1", "fixture/partnerships", Visibility.PRIVATE if private else Visibility.PUBLIC,
                       True)


def companies():
    return (
        Company("parent", "Prism Parent", OrganizationKind.COMPANY, (proof("parent-identity"),)),
        Company("owner", "Prism Studios", OrganizationKind.COMPANY, (proof("owner-identity"),), "parent"),
        Company("agency", "Orbit Agency", OrganizationKind.AGENCY, (proof("agency-identity"),)),
    )


def brands():
    return (
        Brand("prism", "owner", "Prism", "visual-tech", "prism-r1", (proof("prism-identity"),)),
        Brand("spectrum", "owner", "Spectrum", "visual-tech", "spectrum-r1", (proof("spectrum-identity"),)),
    )


def brief(*, requester="owner", brand="prism", received=NOW - timedelta(days=2), respond=NOW + timedelta(days=3)):
    return CampaignBrief(SCOPE.tenant, "campaign", 1, brand, requester, received, respond,
                         Window(NOW + timedelta(days=6), NOW + timedelta(days=8)), FIT, "EUR", 123_400,
                         ("visual-tech",), ("disallow-unapproved-logo",), ("brand-approver",),
                         proof("private-intake", private=True))


def observation(key, brand="prism"):
    return ProspectEvidence(key, brand, (NOW - timedelta(days=40)).date(), True, FIT, (proof(key),))


class Fixture:
    def __init__(self):
        self.catalogue = Catalogue(SCOPE.tenant, companies(), brands(), (observation("history"),))
        self.verified_intake = True
        self.verified_mandate = False
        self.campaign_access = True
        self.optouts, self.withdrawn = set(), set()
        self.loads = []
        self.prospects = Prospects(
            load=self.load,
            authorize=lambda scope, operation: Decision.ALLOW if scope == SCOPE and (
                operation is Access.PROSPECT or self.campaign_access
            ) else Decision.DENY,
            current_evidence=lambda _, ref: ref.evidence_id not in self.withdrawn,
            suppressed=lambda _, key: key in self.optouts,
            verified_intake=lambda *_: self.verified_intake,
            verified_mandate=lambda *_: self.verified_mandate,
            clock=lambda: NOW,
        )

    def load(self, scope, access):
        self.loads.append(access)
        if access is Access.PROSPECT:
            return replace(self.catalogue, campaigns=(), mandates=())
        return self.catalogue

    def rows(self):
        return self.prospects.rank(SCOPE, FIT)["prospects"]


class ProspectTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()

    def test_organization_queue_ranks_corporate_groups_and_keeps_brand_evidence(self):
        f = self.f
        company = Company("studio", "Synthetic AV Production", OrganizationKind.PRODUCTION_COMPANY,
                          (proof("production-identity"),))
        brand = Brand("signal", company.id, "Signal", "av-production", "signal-r1", (proof("signal-identity"),))
        request = brief(brand="spectrum")
        f.catalogue = replace(f.catalogue, companies=(*f.catalogue.companies, company),
                              brands=(*f.catalogue.brands, brand), campaigns=(request,),
                              observations=(*f.catalogue.observations, observation("second-brand", "spectrum"),
                                            observation("festival-installation", brand.id)))
        self.assertEqual(len(f.rows()), 3)
        queue = f.prospects.prioritize_organizations(SCOPE, FIT, limit=2)
        group, independent = queue["organizations"]
        self.assertEqual(group["organization_id"], "parent")
        self.assertEqual(group["representative_prospect"]["brand_id"], "spectrum")
        self.assertEqual(group["representative_prospect"]["intent"], Intent.INBOUND)
        self.assertEqual(independent["organization_kind"], "production_company")
        self.assertEqual(independent["representative_prospect"]["intent"], Intent.SPECULATIVE)
        self.assertEqual(independent["representative_prospect"]["score"], 100)
        self.assertNotIn("budget", json.dumps(queue))
        f.campaign_access = False
        queue = f.prospects.prioritize_organizations(SCOPE, FIT)
        self.assertEqual(queue["organizations"][0]["representative_prospect"]["brand_id"], "prism")
        self.assertNotIn("private-intake", json.dumps(queue))
        f.withdrawn.add("parent-identity")
        queue = f.prospects.prioritize_organizations(SCOPE, FIT)
        self.assertEqual([row["organization_id"] for row in queue["organizations"]], ["studio"])

    def test_public_history_never_implies_active_intent_or_budget(self):
        row, = self.f.rows()
        self.assertEqual(row["intent"], Intent.SPECULATIVE)
        self.assertEqual(row["parent_companies"], ["parent"])
        self.assertTrue(row["relevant_sponsorship_history"])
        self.assertNotIn("budget", json.dumps(row))
        self.assertIsNone(self.f.prospects.campaign(SCOPE, "campaign", 1))
        with self.assertRaises(ContractError):
            replace(brief(), intake=proof("history"))

    def test_private_inbound_requires_scope_and_verification(self):
        f = self.f
        request = brief()
        f.catalogue = replace(f.catalogue, campaigns=(request,))
        f.campaign_access = False
        self.assertEqual(f.rows()[0]["intent"], Intent.SPECULATIVE)
        self.assertNotIn(Access.CAMPAIGN, f.loads)
        f.campaign_access = True
        f.verified_intake = False
        self.assertEqual(f.rows()[0]["intent"], Intent.REVIEW)
        self.assertIsNone(f.prospects.campaign(SCOPE, request.id, 1))
        f.verified_intake = True
        self.assertEqual(f.rows()[0]["intent"], Intent.INBOUND)
        self.assertEqual(f.prospects.campaign(SCOPE, request.id, 1)[0].budget_minor, 123_400)
        f.withdrawn.add(request.intake.evidence_id)
        self.assertEqual(f.rows()[0]["intent"], Intent.SPECULATIVE)
        before = len(f.loads)
        with self.assertRaises(PermissionError):
            f.prospects.rank(Scope("foreign", SCOPE.principal), FIT)
        self.assertEqual(len(f.loads), before)

    def test_sibling_brands_and_mandates_never_inherit_authority(self):
        f = self.f
        request = brief(requester="agency")
        parent_request = replace(request, id="sibling-campaign", requester_org="parent", brand_id="spectrum")
        mandate = AgencyMandate("agency", "prism", request.id, 1, request.fingerprint,
                                Window(NOW - timedelta(days=1), NOW + timedelta(days=30)), (proof("mandate"),))
        f.catalogue = replace(f.catalogue, campaigns=(request, parent_request),
                              observations=(*f.catalogue.observations, observation("sibling", "spectrum")),
                              mandates=(mandate,))
        self.assertEqual([row["intent"] for row in f.rows()], [Intent.MANDATE_REVIEW, Intent.MANDATE_REVIEW])
        f.verified_mandate = True
        self.assertEqual([row["intent"] for row in f.rows()], [Intent.INBOUND, Intent.MANDATE_REVIEW])
        f.optouts.add("agency")
        suppressed = f.rows()[0]
        self.assertEqual(suppressed["intent"], Intent.SPECULATIVE)
        self.assertNotIn("private-intake", {citation["evidence_id"] for citation in suppressed["citations"]})
        self.assertIsNone(f.prospects.campaign(SCOPE, request.id, 1))
        f.optouts.clear()
        f.catalogue = replace(f.catalogue, campaigns=(request, replace(request, revision=2), parent_request))
        self.assertIsNone(f.prospects.campaign(SCOPE, request.id, 1))
        self.assertIsNone(f.prospects.campaign(SCOPE, request.id, 2))

    def test_freshness_deduplication_and_parent_suppression(self):
        f = self.f
        record = f.catalogue.observations[0]
        duplicate = replace(record, evidence=(proof("second-source"),))
        stale = brief(respond=NOW)
        f.catalogue = replace(f.catalogue, campaigns=(stale,), observations=(record, duplicate))
        self.assertEqual(len(f.catalogue.observations), 1)
        row, = f.rows()
        self.assertEqual(row["intent"], Intent.STALE)
        self.assertIn("second-source", {ref["evidence_id"] for ref in row["citations"]})
        f.optouts.add("parent")
        self.assertEqual(f.rows(), [])
        with self.assertRaises(ContractError):
            replace(f.catalogue, observations=(record, replace(duplicate, brand_id="spectrum")))
        with self.assertRaises(ContractError):
            replace(f.catalogue, companies=(replace(companies()[0], parent_id="owner"), *companies()[1:]))

    def test_programme_concepts_require_verified_campaign_and_evidence(self):
        f = self.f
        programme = Programme("mapping-show", "show-r1", FIT, (proof("programme"),))
        elsewhere = replace(programme, id="other-territory", fit=replace(FIT, territory="GB"))
        self.assertFalse(f.prospects.programming(SCOPE, "campaign", 1, (programme,))["suggestions"])
        f.catalogue = replace(f.catalogue, campaigns=(brief(),))
        suggestions = f.prospects.programming(SCOPE, "campaign", 1, (elsewhere, programme))["suggestions"]
        self.assertEqual([row["programme_id"] for row in suggestions], ["mapping-show"])
        self.assertEqual(suggestions[0]["status"], "sponsored_concept_for_clearance")
        f.withdrawn.add("programme")
        self.assertFalse(f.prospects.programming(SCOPE, "campaign", 1, (programme,))["suggestions"])

    def test_multiple_campaign_formats_require_an_exact_reviewed_intake_list(self):
        from vjstv.agency.briefs import Document, extract

        f = self.f
        source = proof("reviewed-source", private=True)
        document = Document(source, "Location: Paris, FR\nTimezone: Europe/Paris\nDates: 2027-02-07..2027-02-10\n"
                                    "Budget: EUR 1000-1500\nFormat: promoted_event | sponsored_performance")
        normalized = extract("campaign", (document,))
        original = brief()
        self.assertNotIn("additional_formats", original.to_wire())
        self.assertEqual(CampaignBrief.parse(original.to_wire()).fingerprint, original.fingerprint)
        request = replace(original, additional_formats=(Format.PROMOTED_EVENT,),
                          intake=replace(original.intake, source_revision=normalized.revision))
        f.catalogue = replace(f.catalogue, campaigns=(request,))
        self.assertEqual(CampaignBrief.parse(request.to_wire()), request)
        f.prospects.verified_intake = normalized_intake(lambda *_: normalized, lambda *_: True, lambda _: 2)
        self.assertEqual(f.prospects.campaign(SCOPE, request.id, 1)[0], request)
        programme = Programme("promoted-event", "event-v1", replace(FIT, format=Format.PROMOTED_EVENT),
                              (proof("event"),))
        other = replace(programme, id="venue", fit=replace(programme.fit, format=Format.VENUE_PARTNERSHIP))
        row, = f.prospects.programming(SCOPE, request.id, 1, (programme, other))["suggestions"]
        self.assertEqual((row["programme_id"], row["score"]), ("promoted-event", 100))
        f.catalogue = replace(f.catalogue, campaigns=(replace(request, additional_formats=(Format.VENUE_PARTNERSHIP,)),))
        self.assertIsNone(f.prospects.campaign(SCOPE, request.id, 1))
        with self.assertRaises(ContractError):
            replace(request, additional_formats=(FIT.format,))
        with self.assertRaises(ContractError):
            replace(request, additional_formats=(Format.PROMOTED_EVENT, Format.PROMOTED_EVENT))

    def test_current_research_register_withdrawal(self):
        register = AdmissionRegister()
        record = ResearchRecord("history", "fixture-r1", "Synthetic sponsorship", "public-root", "VJsTV",
                                rights=RightsState.VERIFIED, access="PUBLIC")
        register.collect(FakeDrive([[record]]))
        self.assertTrue(register.admit("history", "fixture-r1", True))
        admitted = public_research(register, SCOPE.tenant)
        self.assertTrue(admitted(SCOPE, proof("history")))
        self.assertFalse(admitted(SCOPE, proof("history", private=True)))
        register.withdraw("history")
        self.assertFalse(admitted(SCOPE, proof("history")))

    def test_versioned_synthetic_catalogue_replay(self):
        fixture = Path(__file__).with_name("fixtures") / "partnerships" / "prospects.v1.json"
        raw = json.loads(fixture.read_text())
        self.f.catalogue = Catalogue.parse(raw["catalogue"])
        result = [{"brand_id": row["brand_id"], "intent": row["intent"], "score": row["score"]} for row in self.f.rows()]
        self.assertEqual(result, raw["expected"])
        with self.assertRaises(ContractError):
            Catalogue.parse({**raw["catalogue"], "personal_contact": "forbidden"})
