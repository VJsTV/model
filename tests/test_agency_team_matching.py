from dataclasses import replace
from types import SimpleNamespace
import unittest

from test_agency_matching import MatchingFixture, proof
from test_talent_calendar import CalendarFixture
from vjstv.agency.calendar import Resource, ResourceKind
from vjstv.agency.matching import Basis, Feature, Matcher, Quantity, Role
from vjstv.agency.team_matching import TeamMatcher, TeamReview, calendar_team_review
from vjstv.contracts import Decision


class TeamTests(unittest.TestCase):
    def setUp(self):
        self.f = MatchingFixture()
        f = self.f
        self.generalist = replace(
            f.artist("generalist"), roles=(Feature("vj", Basis.VERIFIED, proof("vj")),
                                           Feature("mapper", Basis.VERIFIED, proof("mapper"))),
        )
        self.artist = f.artist("visual")
        self.double_role_artist = replace(self.artist, roles=(*self.artist.roles,
            Feature("mapper", Basis.VERIFIED, proof("alternate-mapper")),
        ))
        self.job = f.project("facade", budget_minor=80000, fixed_cost_minor=1000, roles=(
            Role("visual", "vj", frozenset({"mapping"}), frozenset({"mapping"}), (proof("seat-visual"),)),
            Role("mapping", "mapper", frozenset({"mapping"}), frozenset(), (proof("seat-mapping"),)),
        ))
        f.quotes.update({"generalist": (43000, 2000, 0, "EUR"), "visual": (30000, 1000, 0, "EUR")})
        self.matcher = Matcher(f.auth)
        self.team = TeamMatcher(self.matcher,
                                review_team=lambda *_: TeamReview(Decision.ALLOW, (proof("calendar-team"),)))

    def test_exact_team_covers_two_roles_where_greedy_picks_generalist_first(self):
        result = self.team.staff_project(self.f.scope, self.job, (self.generalist, self.artist))
        self.assertEqual(result["status"], "complete_for_review")
        self.assertEqual(result["unfilled_roles"], [])
        self.assertEqual(
            {row["seat_id"]: row["artist_id"] for row in result["teams"][0]["assignments"]},
            {"visual": "visual", "mapping": "generalist"},
        )
        self.assertTrue(result["teams"][0]["team_citations"])
        self.assertNotIn("total_minor", result["teams"][0])

    def test_combined_budget_travel_and_shared_equipment_constrain_coverage(self):
        for job in (
            replace(self.job, budget_minor=76000),
            replace(self.job, capacity=(Quantity("projector", 1),),
                    roles=tuple(replace(role, equipment=(Quantity("projector", 1),)) for role in self.job.roles)),
        ):
            with self.subTest(job=job):
                result = self.team.staff_project(self.f.scope, job, (self.generalist, self.double_role_artist))
                self.assertEqual(result["status"], "no_complete_team")
                self.assertEqual(len(result["unfilled_roles"]), 1)

    def test_underlying_people_cannot_overlap_across_artist_identity_records(self):
        f = self.f
        original = f.review
        matcher = Matcher(replace(f.auth, review=lambda *args: replace(original(*args), people=frozenset({"same-person"}))))
        result = TeamMatcher(
            matcher, review_team=lambda *_: TeamReview(Decision.ALLOW, (proof("team"),)),
        ).staff_project(f.scope, self.job, (self.generalist, self.double_role_artist))
        self.assertEqual(result["status"], "no_complete_team")
        self.assertEqual(len(result["teams"][0]["assignments"]), 1)

    def test_aggregate_calendar_revocation_and_incomplete_search_fail_safely(self):
        reviewed = []

        def gate(scope, project, rows):
            reviewed.append(tuple(row.artist.record_id for row in rows))
            if len(reviewed) > 1:
                return None
            return TeamReview(Decision.ALLOW, (proof("calendar-team"),))

        result = TeamMatcher(self.matcher, review_team=gate).staff_project(
            self.f.scope, self.job, (self.generalist, self.artist), limit=1,
        )
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(any(row["complete"] for row in result["teams"]))
        limited = self.team.staff_project(self.f.scope, self.job, (self.generalist, self.artist), max_nodes=1)
        self.assertEqual(limited["status"], "needs_review")
        self.assertFalse(limited["search_complete"])

    def test_unknown_joint_calendar_and_missing_scope_never_infer_team(self):
        review = TeamMatcher(self.matcher, review_team=lambda *args: None)
        response = review.staff_project(self.f.scope, self.job, (self.generalist, self.artist))
        self.assertEqual(response["status"], "needs_review")
        self.assertEqual(response["teams"], [])
        self.f.denied.update({("facade", "generalist"), ("facade", "visual")})
        self.assertIsNone(self.team.staff_project(self.f.scope, self.job, (self.generalist, self.artist))["project_id"])

    def test_calendar_requires_distinct_physical_units_for_a_reviewed_equipment_group(self):
        fixture = CalendarFixture()
        role = replace(self.job.roles[0], equipment=(Quantity("projector", 2),))
        job = replace(self.job, roles=(role,), capacity=(Quantity("projector", 2),))
        pair = self.f.review(self.f.scope, job, self.artist, role)
        people = tuple(Resource(ResourceKind.PERSON, person) for person in pair.people)
        kit = tuple(Resource(ResourceKind.EQUIPMENT, name) for name in ("unit-one", "unit-two"))

        def calendar_plan(resources):
            return replace(fixture.plan(resources=resources), tenant_id=self.f.scope.tenant_id,
                           project_id=job.pin.record_id, project_revision=job.pin.revision)

        plan = calendar_plan((*people, kit[0]))
        probes = []

        def availability(principal, plan):
            probes.append(plan)
            return "available"

        ledger = SimpleNamespace(availability=availability)
        review = calendar_team_review(ledger, lambda *_: plan, lambda *_: (proof("calendar-team"),),
                                      equipment_group=lambda *_: "projector")
        self.assertIsNone(review(self.f.scope, job, (pair,)))
        self.assertEqual(probes, [])
        plan = calendar_plan((*people, *kit))
        self.assertEqual(review(self.f.scope, job, (pair,)).decision, Decision.ALLOW)
        self.assertEqual(probes, [plan])
