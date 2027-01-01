from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import json
from threading import Barrier, Thread
import unittest

from vjstv.contracts import ContractError, EvidenceRef, Visibility
from vjstv.partnerships.inventory import (
    Access, BreakPolicy, Campaign, Catalogue, Claim, ClearancePin, Inventory, InventoryConflict,
    InventoryDenied, Observation, Placement, Pool, Scope, Slot, State, Surface, Window,
)


NOW = datetime(2027, 2, 1, tzinfo=timezone.utc)
OWNER = Scope("network-owner", "inventory-owner")
BUYER = Scope("first-client", "planner")
REVIEWER = Scope("first-client", "independent-reviewer")
OBSERVER = Scope("first-client", "independent-observer")
SECOND = Scope("second-client", "planner")
WEEK = NOW + timedelta(days=7)


def proof(key):
    return EvidenceRef(key, "fixture-r1", "fixture/sponsorship", Visibility.PRIVATE, True)


def campaign(tenant="first-client", brand="prism", *, exclusive=()):
    return Campaign(tenant, "campaign", 1, "b" * 64, brand, "visual-tech", exclusive)


def catalogue():
    channel = BreakPolicy("break", Pool(Surface.CHANNEL, "channel-1", "FR"),
                          Window(WEEK, WEEK + timedelta(minutes=10)), 3, 60, 0, (), proof("break-policy"))
    site = BreakPolicy("site", Pool(Surface.PLATFORM, "home-page", "FR"),
                       Window(WEEK, WEEK + timedelta(days=1)), 4, 0, 0, (), proof("site-policy"))
    slots = (
        Slot("opening", 1, channel.id, Placement.OPENING, "edition-one",
             Window(WEEK, WEEK + timedelta(seconds=30)), 1, 25, "sponsored", "schedule-r1", proof("opening")),
        Slot("closing", 1, channel.id, Placement.CLOSING, "edition-one",
             Window(WEEK + timedelta(seconds=50), WEEK + timedelta(seconds=90)), 1, 35,
             "sponsored", "schedule-r1", proof("closing")),
        Slot("special", 1, channel.id, Placement.FESTIVAL_COVERAGE, "edition-one",
             Window(WEEK + timedelta(seconds=90), WEEK + timedelta(seconds=135)), 1, 40,
             "sponsored", "schedule-r1", proof("special")),
        Slot("project-card", 1, site.id, Placement.PROJECT_CARD, "edition-one", site.window, 1, 0,
             "paid_partnership", "site-r1", proof("project-card")),
        Slot("event-card", 1, site.id, Placement.EVENT_PROMOTION, "edition-one", site.window, 2, 0,
             "paid_partnership", "site-r1", proof("event-card")),
    )
    return Catalogue(1, (channel, site), slots)


def claim(key, units=1):
    return Claim(key, 1, units, "c" * 64)


class Fixture:
    def __init__(self, path=":memory:"):
        self.now = NOW
        self.withdrawn = set()
        self.blocked_slots = set()
        self.read_checks = []
        self.inventory = Inventory(
            path, authorize=self.access, evidence_current=lambda _, ref: ref.evidence_id not in self.withdrawn,
            clearance=lambda s, c, item, *_: None if item.slot in self.blocked_slots else ClearancePin(
                item.creative_digest, NOW + timedelta(days=6),
            ),
            verify_review=lambda scope, c, bundle, version, packet, ref: scope == REVIEWER and ref.evidence_id == "approved",
            verify_delivery=lambda scope, c, receipt: scope == OBSERVER and receipt.evidence.evidence_id == "observed",
            clock=lambda: self.now,
        )

    def access(self, scope, action, selected):
        self.read_checks.append((scope, action))
        if action is Access.CATALOGUE:
            return scope == OWNER
        if action is Access.APPROVE:
            return scope == REVIEWER
        if action is Access.OBSERVE:
            return scope in {REVIEWER, OBSERVER}
        return selected is not None and scope in {BUYER, SECOND, REVIEWER, OBSERVER}

    def load(self, stock=None):
        self.inventory.install(OWNER, stock or catalogue(), proof("owner-review"))

    def hold(self, key, claims, scope=BUYER, selected=None, *, expiry=None, generation=1):
        return self.inventory.reserve(scope, selected or campaign(), key, claims,
                                      expiry or NOW + timedelta(days=2), generation=generation)


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.inventory.close)
        self.f.load()

    def test_partial_bundle_rolls_back_and_same_id_retry_is_idempotent(self):
        f = self.f
        request = (claim("project-card"),)
        first = f.hold("already-held", request)
        self.assertEqual(f.hold("already-held", request), first)
        with self.assertRaisesRegex(InventoryConflict, "capacity_exhausted"):
            f.hold("combined", (claim("opening"), *request))
        with self.assertRaises(InventoryDenied):
            f.inventory.get(BUYER, campaign(), "combined")
        self.assertEqual(f.hold("opening-only", (claim("opening"),))["state"], State.HELD)

    def test_multi_tenant_exclusivity_and_channel_ad_load(self):
        f = self.f
        f.hold("exclusive", (claim("project-card"),), selected=campaign(exclusive=("visual-tech",)))
        other = campaign(SECOND.tenant, "spectrum")
        with self.assertRaisesRegex(InventoryConflict, "sponsor_exclusivity"):
            f.hold("competes", (claim("event-card"),), SECOND, other)
        f.hold("opening", (claim("opening"),), selected=campaign(exclusive=("visual-tech",)))
        with self.assertRaisesRegex(InventoryConflict, "sponsor_exclusivity"):
            f.hold("competes-in-break", (claim("closing"),), SECOND, other)
        self.assertEqual(f.inventory.preview(BUYER, campaign(), (claim("special"),)).problems["special"],
                         "ad_load_exceeded")
        self.assertIsNone(f.inventory.preview(BUYER, campaign(), (claim("closing"),)).problem((claim("closing"),)))
        with self.assertRaises(InventoryDenied):
            f.inventory.get(SECOND, other, "exclusive")

    def test_new_category_restriction_displaces_whole_bundle_and_reopens_unaffected_inventory(self):
        f = self.f
        f.hold("combined", (claim("opening"), claim("project-card")))
        original = catalogue()
        channel, site = original.policies
        restricted = replace(original, generation=2,
                             policies=(channel, replace(site, excluded_categories=("visual-tech",))))
        self.assertEqual(Catalogue.parse(restricted.to_wire()), restricted)
        self.assertEqual(f.inventory.install(OWNER, restricted, proof("owner-category-review")),
                         ((BUYER.tenant, "combined"),))
        receipt = f.inventory.get(BUYER, campaign(), "combined")
        self.assertEqual((receipt["state"], receipt["reason"], receipt["review_required"]),
                         (State.DISPLACED, "sponsor_category_restricted", True))
        with self.assertRaisesRegex(InventoryConflict, "sponsor_category_restricted"):
            f.hold("blocked", (claim("project-card"),), generation=2)
        f.hold("channel-only", (claim("opening"),), generation=2)
        approved_category = replace(campaign(), category="cultural-foundation")
        f.hold("permitted-category", (claim("project-card"),), selected=approved_category, generation=2)

    def test_emergency_displaces_entire_bundle_and_preserves_other_window(self):
        f = self.f
        f.hold("bundle", (claim("opening"), claim("project-card")))
        f.hold("other", (claim("closing"),))
        original = catalogue()
        blackout = replace(original.policies[0], blackouts=(original.slots[0].window,))
        updated = replace(original, generation=2, policies=(blackout, original.policies[1]))
        self.assertEqual(f.inventory.install(OWNER, updated, proof("emergency")), ((BUYER.tenant, "bundle"),))
        receipt = f.inventory.get(BUYER, campaign(), "bundle")
        self.assertEqual((receipt["state"], receipt["reason"], receipt["review_required"]),
                         (State.DISPLACED, "editorial_blackout", True))
        self.assertEqual(f.inventory.get(BUYER, campaign(), "other")["state"], State.HELD)
        with self.assertRaisesRegex(InventoryConflict, "editorial_blackout"):
            f.hold("again", (claim("opening"),), generation=2)
        f.hold("manual-platform-only", (claim("project-card"),), generation=2)

    def test_expiry_cancellation_and_current_approval(self):
        f = self.f
        f.hold("short", (claim("opening"),), expiry=NOW + timedelta(minutes=30))
        f.now = NOW + timedelta(minutes=30)
        self.assertEqual(f.inventory.get(BUYER, campaign(), "short")["state"], State.EXPIRED)
        f.hold("replacement", (claim("opening"),))
        f.blocked_slots.add("opening")
        with self.assertRaises(InventoryConflict):
            f.inventory.change(REVIEWER, campaign(), "replacement", 1, Access.APPROVE, proof("approved"))
        f.blocked_slots.clear()
        with self.assertRaises(InventoryDenied):
            f.inventory.change(REVIEWER, campaign(), "replacement", 1, Access.APPROVE, proof("wrong-review"))
        self.assertEqual(f.inventory.change(REVIEWER, campaign(), "replacement", 1, Access.APPROVE, proof("approved"))[
            "state"], State.APPROVED)
        result = f.inventory.change(BUYER, campaign(), "replacement", 2, Access.CANCEL, proof("cancelled"))
        self.assertEqual((result["state"], result["version"]), (State.CANCELLED, 3))
        f.hold("third", (claim("opening"),))

    def test_approval_is_not_delivery_and_requires_exact_independent_receipt(self):
        f = self.f
        requested = claim("opening")
        f.hold("opening", (requested,))
        f.inventory.change(REVIEWER, campaign(), "opening", 1, Access.APPROVE, proof("approved"))
        observation = Observation(requested, "schedule-r1", proof("observed"))
        with self.assertRaises(InventoryConflict):
            f.inventory.change(OBSERVER, campaign(), "opening", 2, Access.OBSERVE, proof("report"),
                               observations=(observation,))
        f.now = WEEK + timedelta(seconds=40)
        with self.assertRaises(InventoryConflict):
            f.inventory.change(OBSERVER, campaign(), "opening", 2, Access.OBSERVE, proof("report"),
                               observations=(replace(observation, schedule_revision="old"),))
        with self.assertRaises(InventoryDenied):
            f.inventory.change(REVIEWER, campaign(), "opening", 2, Access.OBSERVE, proof("report"),
                               observations=(observation,))
        done = f.inventory.change(OBSERVER, campaign(), "opening", 2, Access.OBSERVE, proof("report"),
                                  observations=(observation,))
        self.assertEqual(done["state"], State.DELIVERED)
        self.assertEqual(f.inventory.preview(BUYER, campaign(), (claim("special"),)).problems["special"],
                         "clearance_required")
        # A newly reviewed future placement still counts the earlier delivery toward ad load.
        f.inventory.clearance = lambda *args: ClearancePin("a" * 64, WEEK + timedelta(days=1))
        self.assertEqual(f.inventory.preview(BUYER, campaign(), (claim("special"),)).problems["special"],
                         "ad_load_exceeded")

    def test_duplicate_policy_and_placement_revision_validation(self):
        original = catalogue()
        with self.assertRaises(ContractError):
            replace(original, policies=(*original.policies, replace(original.policies[0], id="duplicate-pool")))
        with self.assertRaises(InventoryConflict):
            self.f.load(replace(original, generation=2, slots=(replace(original.slots[0], duration_seconds=20),
                                                              *original.slots[1:])))
        self.assertEqual(Catalogue.parse(original.to_wire()), original)

    def test_versioned_fixture_with_protected_and_labelled_placements(self):
        path = Path(__file__).with_name("fixtures") / "partnerships" / "inventory.v1.json"
        body = json.loads(path.read_text())
        self.assertEqual(Catalogue.parse(body), catalogue())
        for item in body["slots"]:
            self.assertIn(item["disclosure"], {"sponsored", "paid_partnership"})

    def test_concurrent_holds_for_last_unit(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "inventory.sqlite3"
            initial = Fixture(path)
            initial.load()
            initial.inventory.close()
            barrier = Barrier(2)
            results = []

            def reserve(scope, label):
                runner = Fixture(path)
                try:
                    barrier.wait(timeout=5)
                    results.append(runner.hold(label, (claim("project-card"),), scope,
                                               campaign(scope.tenant, label))["state"])
                except InventoryConflict as failure:
                    results.append(str(failure))
                finally:
                    runner.inventory.close()

            threads = [Thread(target=reserve, args=(scope, label))
                       for scope, label in ((BUYER, "prism"), (SECOND, "spectrum"))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
            self.assertCountEqual(results, [State.HELD, "capacity_exhausted"])
