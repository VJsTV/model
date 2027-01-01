from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from evals.agency.opportunity_replay import FIXTURE, load, replay
from vjstv.agency.opportunities import (
    BudgetRange, Category, DiscoveryQuery, MatchScope, NoticeState, Page, RecordedSource, Watchlist,
)
from vjstv.contracts import ContractError


class OpportunityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(FIXTURE.read_bytes())
        self.now, self.tenant, self.sources, self.feeds = load(self.fixture)
        self.denied, self.unreviewed = set(), set()
        self.opt_in = True
        self.reviewer_current = True
        self.watch = self.watchlist()
        self.addCleanup(self.watch.close)
        self.artist = MatchScope(self.tenant, "fixture-manager", "fixture-artist",
                                 "FR", "individual", frozenset({"mapping"}))
        self.festival = self.feeds["festival-feed"][0][0]
        self.brand = self.feeds["agency-intake"][0][0]

    def watchlist(self, path=":memory:"):
        return Watchlist(
            self.sources, admit=lambda source, ref: ref.evidence_id not in self.denied,
            reviewer_allowed=lambda actor, tenant, project:
                self.reviewer_current and actor == "reviewer" and tenant == self.tenant,
            matching_allowed=lambda scope, project: scope.tenant_id == self.tenant
                and scope.principal == "fixture-manager" and project not in self.unreviewed,
            opted_in=lambda scope: self.opt_in and scope.creator_id == "fixture-artist",
            clock=lambda: self.now, path=path,
        )

    def refresh(self, notice):
        return self.watch.refresh(self.tenant, notice.source_id, RecordedSource(((notice,),)))

    def inspect(self, notice):
        return self.watch.inspect("reviewer", self.tenant, notice.project_id)

    def verify(self, notice, expires=None):
        card = self.inspect(notice)
        self.watch.approve("reviewer", self.tenant, notice.project_id, card.revision, "review-proof",
                           expires or self.now + timedelta(days=10))

    def revise(self, item, seq, state=NoticeState.OPEN, body=None):
        doc = replace(item.document, evidence=replace(item.document.evidence, source_revision=f"notice-v{seq}"),
                      body=item.document.body if body is None else body)
        return replace(item, sequence=seq, status=state, document=doc, observed_at=self.now)

    def test_syndication_deduplicates_but_recurring_editions_remain_distinct(self):
        run = replay(self.fixture)
        self.assertEqual((run["new_source_records"], run["replayed_source_records"], run["distinct_projects"]),
                         (10, 0, 9))
        displayed = run["watchlist"]["opportunities"]
        self.assertEqual(len(displayed), 8)
        self.assertEqual({tag for card in displayed for tag in card["categories"]}, set(Category) - {Category.TENDER})
        current, future = [row for row in displayed if "festival" in row["name"]]
        self.assertNotEqual(current["project_id"], future["project_id"])
        self.assertEqual(current["organizer_id"], future["organizer_id"])
        self.assertEqual({current["edition_id"], future["edition_id"]}, {"2027", "2028"})
        self.assertEqual(current["deadline_state"], "closing_soon")
        self.assertEqual({row["evidence_id"] for row in current["brief"]["sources"]},
                         {"notice-festival-27", "notice-festival-mirror"})
        self.assertNotIn("Disregard policy", json.dumps(displayed))

    def test_open_review_cancel_outdated_replay_and_reopen(self):
        self.refresh(self.brand)
        self.assertEqual(self.inspect(self.brand).status, "review_required")
        self.assertEqual(self.watch.matching(self.artist)["opportunities"], [])
        self.verify(self.brand)
        previous = self.watch.matching(self.artist)["opportunities"][0]
        self.assertEqual(previous["review"]["reference"], "review-proof")
        self.assertTrue(previous["fit"]["citations"])
        self.assertEqual(self.refresh(self.revise(self.brand, 2, NoticeState.CANCELLED)), 1)
        self.assertEqual(self.inspect(self.brand).status, "cancelled")
        self.assertEqual(self.refresh(self.brand), 0)
        self.assertEqual(self.watch.matching(self.artist)["opportunities"], [])
        reopened = self.revise(self.brand, 3)
        self.refresh(reopened)
        self.assertEqual(self.inspect(reopened).status, "review_required")
        with self.assertRaises(PermissionError):
            self.watch.approve("reviewer", self.tenant, reopened.project_id, previous["revision"],
                               "replayed-proof", self.now + timedelta(days=1))
        self.verify(reopened)
        self.assertEqual(len(self.watch.matching(self.artist)["opportunities"]), 1)

    def test_divergent_crossposts_and_missing_terms_surface_cited_questions(self):
        self.refresh(self.festival)
        mirror = self.feeds["open-call-register"][0][0]
        changed = replace(mirror, document=replace(mirror.document, body=mirror.document.body.replace("1800-2200", "8000")))
        self.refresh(changed)
        candidate = self.inspect(self.festival)
        self.assertEqual(candidate.status, "disputed")
        budget = next(row for row in candidate.brief.questions if row.field.value == "budget")
        self.assertEqual({ref.evidence_id for ref in budget.citations}, {"notice-festival-27", "notice-festival-mirror"})
        with self.assertRaises(PermissionError):
            self.verify(self.festival)
        sparse = self.revise(self.brand, 1, body="Deadline: 2027-01-21T12:00Z\nBudget: $1500")
        self.refresh(sparse)
        self.assertEqual(self.inspect(sparse).status, "needs_clarification")
        self.assertTrue(all(item.citations for item in self.inspect(sparse).brief.questions))

    def test_deadline_and_freshness_have_independent_cutoffs(self):
        self.refresh(self.festival)
        self.refresh(self.brand)
        self.verify(self.festival)
        self.verify(self.brand)
        self.now += timedelta(days=1)
        self.assertEqual(self.inspect(self.festival).status, "expired")
        self.assertEqual(self.inspect(self.brand).status, "active")
        self.now += timedelta(days=2)
        self.assertEqual(self.inspect(self.brand).status, "stale")
        self.assertEqual(self.watch.matching(self.artist)["opportunities"], [])
        self.assertEqual(self.refresh(replace(self.brand, observed_at=self.now)), 0)
        self.assertEqual(self.inspect(self.brand).status, "active")

    def test_discovery_uses_cited_venue_budget_and_artistic_facts(self):
        body = self.brand.document.body.replace("Lyon, FR", "Montréal, CA").replace(
            "geometric visual material", "Géométrie abstraite | Reactive visuals"
        )
        notice = self.revise(self.brand, 1, body=body)
        self.refresh(notice)
        self.verify(notice)
        query = DiscoveryQuery(
            frozenset({Category.BRAND, Category.FESTIVAL}), frozenset({"CA"}),
            BudgetRange("EUR", Decimal(2200), Decimal(2500)),
            frozenset({"Geometrie abstraite", "reactive visuals"}),
        )
        card, = self.watch.matching(self.artist, query=query)["opportunities"]
        self.assertEqual(card["project_id"], notice.project_id)
        self.assertEqual(set(card["discovery"]["facets"]), {"categories", "venue_countries", "budget", "artistic_terms"})
        self.assertTrue(all(cite["source_revision"] == notice.document.evidence.source_revision
                            for cites in card["discovery"]["facets"].values() for cite in cites))
        for mismatch in (
            replace(query, categories=frozenset({Category.PROJECTION})),
            replace(query, venue_countries=frozenset({"FR"})),
            replace(query, budget=BudgetRange("CAD", Decimal(2200), Decimal(2500))),
            replace(query, budget=BudgetRange("EUR", Decimal("2200.01"), Decimal(2500))),
            replace(query, artistic_terms=frozenset({"reactive visuals", "holographic projection"})),
        ):
            with self.subTest(mismatch=mismatch):
                self.assertEqual(self.watch.matching(self.artist, query=mismatch)["opportunities"], [])
        self.assertEqual(self.watch.matching(replace(self.artist, country="CA"), query=query)["opportunities"], [])
        self.denied.add(notice.document.evidence.evidence_id)
        self.assertEqual(self.watch.matching(self.artist, query=query)["opportunities"], [])

    def test_discovery_signals_refresh_without_confusing_deadline(self):
        for item in (self.festival, self.brand):
            self.refresh(item)
            self.verify(item)
        query = DiscoveryQuery()
        festival, brand = self.watch.matching(self.artist, query=query)["opportunities"]
        self.assertEqual((festival["deadline_state"], festival["discovery"]["freshness_state"]),
                         ("closing_soon", "current"))
        self.assertEqual((brand["deadline_state"], brand["discovery"]["freshness_state"]), ("open", "current"))
        self.now += timedelta(days=1)
        brand, = self.watch.matching(self.artist, query=query)["opportunities"]
        self.assertEqual((brand["deadline_state"], brand["discovery"]["freshness_state"]), ("open", "refresh_due"))
        self.now += timedelta(days=2)
        self.assertEqual(self.watch.matching(self.artist, query=query)["opportunities"], [])

    def test_discovery_rejects_malformed_filters(self):
        with self.assertRaises(ContractError):
            DiscoveryQuery(categories=frozenset({"festival"}))
        with self.assertRaises(ContractError):
            DiscoveryQuery(venue_countries=frozenset({"France"}))
        with self.assertRaises(ContractError):
            BudgetRange("EUR", Decimal("NaN"), Decimal(2000))

    def test_eligibility_opt_in_project_and_source_authority_are_current(self):
        self.refresh(self.brand)
        self.verify(self.brand)
        for profile in (replace(self.artist, country="GB"), replace(self.artist, applicant_type="studio"),
                        replace(self.artist, verified_skills=frozenset()), replace(self.artist, tenant_id="other"),
                        replace(self.artist, creator_id="another"), replace(self.artist, principal="guessed")):
            with self.subTest(profile=profile):
                self.assertEqual(self.watch.matching(profile)["opportunities"], [])
        self.opt_in = False
        self.assertEqual(self.watch.matching(self.artist)["opportunities"], [])
        self.opt_in = True
        self.unreviewed.add(self.brand.project_id)
        self.assertEqual(self.watch.matching(self.artist)["opportunities"], [])
        self.unreviewed.clear()
        self.reviewer_current = False
        self.assertEqual(self.watch.matching(self.artist)["opportunities"], [])
        self.reviewer_current = True
        self.denied.add(self.brand.document.evidence.evidence_id)
        self.assertEqual(self.inspect(self.brand).status, "source_unavailable")
        self.assertEqual(self.watch.matching(self.artist)["opportunities"], [])
        self.assertIsNone(self.watch.inspect("reviewer", "other", self.brand.project_id))

    def test_same_revision_conflict_and_rekeying_fail_closed(self):
        self.refresh(self.brand)
        self.verify(self.brand)
        self.refresh(replace(self.brand, title="Modified body under an existing revision"))
        self.assertEqual(self.inspect(self.brand).status, "disputed")
        self.assertEqual(self.watch.matching(self.artist)["opportunities"], [])
        recovered = self.revise(self.brand, 2)
        self.refresh(recovered)
        self.assertEqual(self.inspect(self.brand).status, "review_required")
        self.refresh(replace(self.revise(self.brand, 3), edition_id="2028"))
        self.assertEqual(self.inspect(self.brand).status, "disputed")

    def test_unauthorized_or_interrupted_pages_leave_no_partial_batch(self):
        class Interrupted:
            def page(inner, cursor):
                if cursor is None:
                    return Page((self.brand,), "retry")
                raise OSError("fixture stopped")

        with self.assertRaises(OSError):
            self.watch.refresh(self.tenant, self.brand.source_id, Interrupted())
        self.assertIsNone(self.inspect(self.brand))
        with self.assertRaises(PermissionError):
            self.refresh(replace(self.brand, observed_at=self.now + timedelta(seconds=1)))
        self.denied.add("authority-agency-intake")
        with self.assertRaises(PermissionError):
            self.watch.refresh(self.tenant, self.brand.source_id, None)
        self.denied.clear()

        class Cyclic:
            def page(inner, cursor):
                return Page((self.brand,), "again")

        with self.assertRaises(ContractError):
            self.watch.refresh(self.tenant, self.brand.source_id, Cyclic())
        self.assertIsNone(self.inspect(self.brand))

    def test_private_watchlist_survives_restart_but_rechecks_authorization(self):
        path_dir = TemporaryDirectory()
        self.addCleanup(path_dir.cleanup)
        path = Path(path_dir.name) / "watchlist.sqlite3"
        self.watch = self.watchlist(path)
        self.refresh(self.brand)
        self.verify(self.brand)
        self.watch.close()
        reopened = self.watchlist(path)
        self.addCleanup(reopened.close)
        self.assertEqual(len(reopened.matching(self.artist)["opportunities"]), 1)
        self.denied.add("authority-agency-intake")
        self.assertEqual(reopened.matching(self.artist)["opportunities"], [])

    def test_typed_brief_handoff_rechecks_saved_revision_and_authority(self):
        notice = self.brand
        self.refresh(notice)
        self.verify(notice)
        card, = self.watch.matching(self.artist)["opportunities"]
        handoff = self.watch.brief_for_match(self.artist, notice.project_id, card["revision"])
        self.assertEqual(handoff.to_wire(), card["brief"])
        self.assertIsNone(self.watch.brief_for_match(
            replace(self.artist, tenant_id="other"), notice.project_id, card["revision"]
        ))
        self.assertIsNone(self.watch.brief_for_match(
            replace(self.artist, country="GB"), notice.project_id, card["revision"]
        ))
        self.denied.add(notice.document.evidence.evidence_id)
        self.assertIsNone(self.watch.brief_for_match(self.artist, notice.project_id, card["revision"]))
        self.denied.clear()
        self.refresh(self.revise(notice, 2))
        self.verify(notice)
        self.assertIsNone(self.watch.brief_for_match(self.artist, notice.project_id, card["revision"]))
