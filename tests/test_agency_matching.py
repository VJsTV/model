from dataclasses import replace
import unittest

from vjstv.agency.matching import (
    Artist, Authority, Basis, Description, Feature, Gate, GateDecision, Matcher, Mode, PairReview,
    Pin, Project, Quantity, Quote, Role, Scope, SemanticSignal,
)
from vjstv.contracts import Decision, EvidenceRef, Visibility


def proof(key):
    return EvidenceRef(key, "synthetic-r1", "fixture/matching", Visibility.PUBLIC, True)


class MatchingFixture:
    def __init__(self):
        self.scope = Scope("tenant", "fixture-manager")
        self.hidden = set()
        self.denied = set()
        self.blocked = {}
        self.quotes = {}
        self.models = []
        self.auth = Authority(self.permit, self.admit, self.review)

    def permit(self, scope, project, artist):
        return scope == self.scope and (project.record_id, artist.record_id) not in self.denied

    def admit(self, scope, evidence):
        return scope == self.scope and evidence.evidence_id not in self.hidden

    def review(self, scope, project, artist, role):
        key = project.pin.record_id, artist.pin.record_id
        blocked = self.blocked.get(key)
        price = self.quotes.get(artist.pin.record_id, (40000, 2000, 0, "EUR"))
        controls = tuple(
            GateDecision(gate, Decision.DENY if gate is blocked else Decision.ALLOW, (proof(gate.value),))
            for gate in Gate
        )
        return PairReview(project.pin, artist.pin, role.seat_id, controls,
                          Quote(price[3], *price[:3], (proof("quote"),)), frozenset({artist.pin.record_id}))

    def artist(self, key, *, skill="mapping", basis=Basis.VERIFIED, style="geometry"):
        return Artist(
            Pin("tenant", key, "artist-r1", (proof(key),)), key,
            (Feature("vj", Basis.VERIFIED, proof("role-" + key)),),
            (Feature(skill, basis, proof("skill-" + key)),),
            (Feature(style, Basis.DECLARED, proof("style-" + key)),),
            (Feature("installation", Basis.DECLARED, proof("preferences-" + key)),),
            Description("mapping geometric " + style, (proof("text-" + key),)),
        )

    def project(self, key, **changes):
        return replace(Project(
            Pin("tenant", key, "project-r1", (proof(key),)), "installation", "FR",
            (Role("visual", "vj", frozenset({"mapping"}), frozenset({"mapping"}), (proof("requirements"),)),),
            (Feature("geometry", Basis.DECLARED, proof("project-style")),),
            Description("mapping geometry facade", (proof("project-summary"),)),
            "EUR", 75000, 5000,
        ), **changes)


class BidirectionalTests(unittest.TestCase):
    def setUp(self):
        self.f = MatchingFixture()
        self.engine = Matcher(self.f.auth)

    def test_both_directions_enforce_same_hard_gates(self):
        p = self.f.project("facade")
        eligible, blocked = self.f.artist("cold"), self.f.artist("star")
        self.f.blocked["facade", "star"] = Gate.AVAILABILITY
        deny = self.f.project("blocked")
        self.f.blocked["blocked", "cold"] = Gate.RIGHTS
        clients = self.engine.shortlist_artists(self.f.scope, p, "visual", (eligible, blocked))
        artist = self.engine.match_projects(self.f.scope, eligible, (deny, p))
        self.assertEqual([row["artist_id"] for row in clients["recommendations"]], ["cold"])
        self.assertEqual([row["project_id"] for row in artist["recommendations"]], ["facade"])
        self.assertEqual(clients["rejected"][0]["issues"][0]["code"], "availability")
        self.assertEqual(artist["rejected"][0]["issues"][0]["code"], "rights")
        for recommendation in clients["recommendations"] + artist["recommendations"]:
            self.assertTrue(all(row["citations"] for row in recommendation["reasons"]))

    def test_missing_technical_quote_currency_and_resources_are_reviewed(self):
        p = self.f.project("facade")
        learners = self.f.artist("declared", basis=Basis.DECLARED)
        a = self.f.artist("unknown-price")
        b = self.f.artist("other-currency")
        c = self.f.artist("unpriced-travel")
        self.f.quotes.update({"unknown-price": (None, 0, 0, "EUR"), "other-currency": (15000, 0, 0, "JPY"),
                              "unpriced-travel": (15000, None, 0, "EUR")})
        result = self.engine.shortlist_artists(self.f.scope, p, "visual", (learners, a, b, c))
        self.assertEqual(result["recommendations"], [])
        outcomes = {r["artist_id"]: (r["decision"], r["issues"][0]["code"]) for r in result["rejected"]}
        self.assertEqual(outcomes, {"declared": ("REVIEW", "verified_capabilities"),
                                    "other-currency": ("DENY", "budget"),
                                    "unknown-price": ("REVIEW", "budget"), "unpriced-travel": ("REVIEW", "budget")})
        gear = self.f.project("gear", roles=(replace(p.roles[0], equipment=(Quantity("projector", 1),)),))
        result = self.engine.shortlist_artists(self.f.scope, gear, "visual", (self.f.artist("artist"),))
        self.assertEqual(result["rejected"][0]["issues"][0]["code"], "shared_resources")

    def test_hidden_candidates_never_reach_semantic_scoring_and_revocation_drops_cached_result(self):
        job = self.f.project("p")
        visible = self.f.artist("visible")
        denied = self.f.artist("denied")
        self.f.denied.add(("p", "denied"))

        def semantic(scope, left, right):
            self.f.models.append(right.evidence)
            self.f.hidden.add("rights")
            return SemanticSignal(9500, "fixture-space", (proof("embedding-proof"),))

        result = Matcher(self.f.auth, semantic=semantic).shortlist_artists(
            self.f.scope, job, "visual", (visible, denied), mode=Mode.LOCAL_EMBEDDING,
        )
        self.assertEqual(len(self.f.models), 1)
        self.assertEqual(self.f.models[0][0].evidence_id, "text-visible")
        self.assertEqual(result["recommendations"], [])
        self.assertEqual(result["rejected"], [])

    def test_no_paid_boost_input_and_same_eligibility_across_rankers(self):
        p = self.f.project("p")
        artists = self.f.artist("one"), self.f.artist("two", style="light")
        engine = Matcher(self.f.auth, semantic=lambda _, left, right:
                         SemanticSignal(9000 if "light" in right.text else 500, "embeddings",
                                        (proof("embedding-proof"),)))
        result = [engine.shortlist_artists(self.f.scope, p, "visual", artists, mode=mode) for mode in Mode]
        self.assertTrue(all({row["artist_id"] for row in report["recommendations"]} == {"one", "two"}
                            for report in result))
        self.assertEqual(result[0]["recommendations"][0]["artist_id"], "one")
        self.assertEqual(result[-1]["recommendations"][0]["artist_id"], "two")
        self.assertNotIn("sponsor", Project.__dataclass_fields__)
        self.assertNotIn("advertiser_spend", Artist.__dataclass_fields__)

    def test_current_evidence_loss_blocks_portfolio_and_tenant_guess_never_emits_ids(self):
        p = self.f.project("p")
        a = self.f.artist("artist")
        other = replace(a, pin=replace(a.pin, tenant_id="other"))
        result = self.engine.shortlist_artists(self.f.scope, p, "visual", (other,))
        self.assertEqual(result["rejected"], [])
        self.f.hidden.add("skill-artist")
        result = self.engine.shortlist_artists(self.f.scope, p, "visual", (a,))
        self.assertEqual(result["rejected"][0]["decision"], "REVIEW")
        self.assertEqual(result["recommendations"], [])

    def test_partial_pair_review_is_never_an_allow(self):
        p = self.f.project("p")
        a = self.f.artist("artist")
        engine = Matcher(Authority(
            self.f.permit, self.f.admit,
            lambda *args: replace(self.f.review(*args), controls=()),
        ))
        self.assertEqual(engine.shortlist_artists(self.f.scope, p, "visual", (a,))["recommendations"], [])
