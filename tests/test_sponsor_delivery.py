from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest

from vjstv.broadcast import ApplyReceipt, PlaybackReport, Schedule, Scheduler, Slot
from vjstv.contracts import ContractError, EvidenceRef, Visibility
from vjstv.partnerships.delivery import (
    AccessWindow, Apply, Binding, Interval, Medium, Obligation, Outcome, Phase, Playback, PlaybackState, Reach,
    Reconciler, Render, Scope, SiteCoverage, Witness,
)
from vjstv.partnerships.delivery_remedies import CreditTerms, RemedyReview, Replacement
from vjstv.partnerships.delivery_adapters import applied_broadcast, playback_observation


START = datetime(2027, 2, 1, 21, tzinfo=timezone.utc)
AS_OF = START + timedelta(minutes=20)
DRAFT = Scope("synthetic-studio", "first-campaign", "report-owner")
REVIEW = replace(DRAFT, principal="independent-reviewer")
CREATIVE = "a" * 64
OTHER = "b" * 64
FIXTURE = Path(__file__).with_name("fixtures") / "partnerships" / "sponsor-delivery.v1.json"


def proof(key, public=False):
    return EvidenceRef(key, "fixture-r1", "fixture/delivery", Visibility.PUBLIC if public else Visibility.PRIVATE, True)


def moment(seconds):
    return START + timedelta(seconds=seconds)


def interval(start, end):
    return Interval(moment(start), moment(end))


def obligation(medium=Medium.CHANNEL, promised=30):
    channel = medium is Medium.CHANNEL
    return Obligation(Binding(DRAFT.tenant, DRAFT.campaign, 1, "broadcast" if channel else "website",
                              medium, "channel-1" if channel else "viewer-site", "FR", "schedule-r2",
                              "opening" if channel else "project-card", "sponsored-creative"), CREATIVE,
                      interval(0, 30), promised, proof("approved-claim"))


def applied(item):
    return Apply(item.binding, "approved-attempt", "publisher", START, START, proof("applied"))


def witness(item, identity, end, *, observer="independent", delay=1, public=False):
    return Witness(item.binding, identity, observer, moment(end + delay), proof(identity, public=public))


def playback(item, identity, start, end, *, creative=CREATIVE, state=PlaybackState.PROGRESSING, delay=1):
    return Playback(witness(item, identity, end, delay=delay),
                    None if state is PlaybackState.OUTAGE else "approved-attempt", interval(start, end), creative, state)


def render(item, identity, at, *, event="render-1", visible=True, creative=CREATIVE, viewable=None):
    return Render(witness(item, identity, at), "approved-attempt", event, moment(at), creative, visible, viewable,
                  None if viewable is None else proof(f"viewable-{identity}"))


class Fixture:
    def __init__(self):
        self.revoked = set()
        self.clear = lambda item: (item.window,)
        self.trusted_applies = {"approved-attempt"}
        self.engine = Reconciler(
            authorize=lambda scope, revision: scope in {DRAFT, REVIEW} and revision == 1,
            evidence_current=lambda _, ref: ref.evidence_id not in self.revoked,
            accepted_apply=lambda _, item, row: row.attempt in self.trusted_applies,
            independent=lambda _, item, observation: observation.witness.observer == "independent",
            access_windows=lambda _, item: AccessWindow(item.binding, item.creative_digest, self.clear(item), proof("clearance")),
            viewability=lambda scope, item, row: scope == DRAFT,
            audience=lambda *_: True,
        )

    def results(self, item, observations, *, applies=None):
        return self.engine.reconcile(DRAFT, 1, (item,), (applied(item),) if applies is None else applies,
                                     observations, as_of=AS_OF)

    def wire(self, item, observations, *, applies=None):
        return self.results(item, observations, applies=applies).to_wire()["obligations"][0]


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()

    def test_sponsor_summary_requires_current_recipient_and_separates_measures(self):
        channel, site = obligation(), obligation(Medium.WEBSITE, promised=1)
        planned = (channel, site)
        applies = (applied(channel), applied(site))
        observations = (playback(channel, "playing", 0, 15),
                        playback(channel, "frozen", 15, 30, state=PlaybackState.FROZEN), render(site, "site", 5))

        def summarize(authorized, recipient="sponsor", applies=applies, observations=observations):
            return self.f.engine.sponsor_report(DRAFT, 1, recipient, planned, applies, observations,
                                                as_of=AS_OF, authorize_recipient=authorized)

        allow = lambda scope, revision, recipient: (scope, revision, recipient) == (DRAFT, 1, "sponsor")
        summary = summarize(allow)
        broadcast, website = summary["obligations"]
        self.assertEqual((broadcast["promised"], broadcast["verified_playable_seconds"]), ("30", "15"))
        self.assertEqual(broadcast["state"], "missed")
        self.assertEqual(website["verified_page_renders"], 1)
        self.assertIsNone(website["measurable_impressions"])
        self.assertIsNone(website["measured_unique_people"])
        self.assertFalse({"creative_digest", "exclusions", "timed_coverage"} & broadcast.keys())
        self.assertEqual(summarize(allow, applies=(), observations=())["obligations"][0]["phase"], "planned")
        with self.assertRaises(PermissionError):
            summarize(allow, recipient="other-sponsor")
        permissions = iter((True, False))
        with self.assertRaises(PermissionError):
            summarize(lambda *_: next(permissions))

    def test_timed_playback_report_keeps_frozen_frames_and_refuses_wrong_revision(self):
        item = obligation()
        binding = item.binding
        scheduler = Scheduler((binding.outlet,), receipt_allowed=lambda _: True)
        scheduler.stage(Schedule(binding.schedule_revision,
                                 (Slot(binding.outlet, binding.asset, START, moment(30), True, binding.placement),)))
        scheduler.tick(binding.outlet, START)
        operation = scheduler.pending_operation(binding.outlet)
        receipt = ApplyReceipt(operation, "publisher", True, START)
        confirmed = applied_broadcast(item, receipt, scheduler.acknowledge(receipt, START), proof("apply"), START,
                                      verify_acceptance=lambda *_: True)
        source = proof("independent-probe")
        raw = PlaybackReport(operation, "independent", START, moment(15), 10, 10, True)
        verify = lambda _, report, digest, evidence, received: report == raw and digest == CREATIVE and evidence == source
        frozen = playback_observation(item, raw, CREATIVE, source, moment(16), verify_observation=verify)
        self.assertEqual((frozen.state, frozen.attempt), (PlaybackState.FROZEN, confirmed.attempt))
        wrong_revision = replace(raw, operation=replace(operation, revision="stale-revision"))
        with self.assertRaises(ContractError):
            playback_observation(item, wrong_revision, CREATIVE, source, moment(16), verify_observation=lambda *_: True)
        with self.assertRaises(ContractError):
            playback_observation(item, raw, CREATIVE, source, moment(14), verify_observation=verify)

    def test_overlap_and_duplicate_receipts_only_credit_union(self):
        item = obligation()
        first = playback(item, "a", 0, 20)
        second = playback(item, "b", 10, 30)
        value = self.f.wire(item, (first, second, first))
        self.assertEqual(value["verified_playable_seconds"], "30")
        self.assertEqual(value["credited"], "30")
        self.assertEqual(value["phase"], "verified")
        self.assertEqual(value["state"], "delivered")
        self.assertIsNone(value["measured_unique_people"])

    def test_frozen_stream_despite_accepted_apply_and_partial_outage(self):
        item = obligation()
        row = self.f.wire(item, (playback(item, "freeze", 0, 20, state=PlaybackState.FROZEN),))
        self.assertEqual((row["phase"], row["state"], row["verified_playable_seconds"]), ("observed", "missed", "0"))
        self.assertEqual((row["confirmed_missed"], row["unknown"]), ("20", "10"))
        self.assertEqual(row["exclusions"]["frozen"], 1)
        self.assertEqual(self.f.wire(item, ())["phase"], "applied")
        outage = playback(item, "independent-outage", 0, 5, creative=None, state=PlaybackState.OUTAGE)
        row = self.f.wire(item, (outage,), applies=())
        self.assertEqual(row["confirmed_missed"], "5")

    def test_wrong_creative_expired_rights_and_late_receipts_cannot_earn_credit(self):
        item = obligation()
        wrong = playback(item, "incorrect", 0, 10, creative=OTHER)
        expired = playback(item, "outside-license", 15, 30)
        late = playback(item, "delayed", 0, 10, delay=121)
        old = replace(expired, witness=replace(expired.witness, binding=replace(item.binding, schedule_revision="old")))
        self.f.clear = lambda _: (interval(0, 15),)
        row = self.f.wire(item, (wrong, expired, late, old))
        self.assertEqual((row["credited"], row["confirmed_missed"], row["outside_clearance_seconds"]), ("0", "10", "15"))
        self.assertEqual(row["exclusions"]["incorrect_creative"], 1)
        self.assertEqual(row["exclusions"]["late_or_future_observation"], 1)
        self.assertEqual(row["exclusions"]["wrong_revision_or_placement"], 1)

    def test_conflicting_playback_and_receipts_are_disputed(self):
        item = obligation()
        first = playback(item, "a", 0, 20)
        conflict = playback(item, "b", 10, 30, state=PlaybackState.FROZEN)
        row = self.f.wire(item, (first, conflict))
        self.assertEqual((row["credited"], row["confirmed_missed"], row["disputed"], row["state"]),
                         ("10", "10", "10", "disputed"))
        corrupt_duplicate = replace(first, state=PlaybackState.UNPLAYABLE)
        row = self.f.wire(item, (first, corrupt_duplicate))
        self.assertEqual((row["credited"], row["disputed"], row["unknown"]), ("0", "20", "10"))

    def test_replay_delayed_apply_or_untrusted_observer_earns_nothing(self):
        item = obligation()
        event = playback(item, "a", 0, 30)
        stale_apply = replace(applied(item), binding=replace(item.binding, schedule_revision="old"))
        self.assertEqual(self.f.wire(item, (event,), applies=(stale_apply,))["phase"], "planned")
        late_apply = replace(applied(item), received_at=moment(121))
        self.assertEqual(self.f.wire(item, (event,), applies=(late_apply,))["credited"], "0")
        same_publisher = replace(event, witness=replace(event.witness, observer="publisher"))
        self.assertEqual(self.f.wire(item, (same_publisher,))["credited"], "0")
        self.f.revoked.add("clearance")
        self.assertEqual(self.f.wire(item, (event,))["state"], "unknown")

    def test_website_renders_viewability_and_reach_keep_independent_denominators(self):
        item = obligation(Medium.WEBSITE, 3)
        seen = render(item, "page-a", 5, viewable=True)
        measured = render(item, "page-b", 6, event="render-2", viewable=False)
        unknown = render(item, "page-c", 7, event="render-3")
        unlabeled = render(item, "page-d", 8, event="render-4", visible=False, viewable=True)
        events = (seen, seen, measured, unknown, unlabeled)
        row = self.f.wire(item, events)
        self.assertEqual(row["verified_page_renders"], 3)
        self.assertEqual(row["measurable_impressions"], 1)
        self.assertEqual(row["viewability_measured_renders"], 2)
        self.assertIsNone(row["verified_playable_seconds"])
        self.assertIsNone(row["measured_unique_people"])
        self.assertEqual(row["exclusions"]["missing_sponsorship_label"], 1)
        reach = Reach(witness(item, "audited-reach", 30, public=True), interval(0, 30), CREATIVE, 2, "independent-aggregate")
        self.assertEqual(self.f.wire(item, (*events, reach))["measured_unique_people"], 2)
        self.assertEqual(self.f.wire(item, (*events, reach, replace(reach, unique_people=1)))["measured_unique_people"], None)
        self.assertIsNone(self.f.wire(item, (unknown,))["measurable_impressions"])

    def test_missing_website_data_remains_unknown_until_complete_export(self):
        item = obligation(Medium.WEBSITE, 3)
        shown = render(item, "first", 5)
        coverage = SiteCoverage(witness(item, "complete-record", 30), interval(0, 30), ("first",))
        self.assertEqual(self.f.wire(item, (shown,))["unknown"], 2)
        self.assertEqual(self.f.wire(item, (shown, coverage))["confirmed_missed"], 2)
        missing = replace(coverage, render_receipt_ids=("first", "missing"))
        assert self.f.wire(item, (shown, missing))["unknown"] == 2
        assert self.f.wire(item, (shown, coverage, missing))["confirmed_missed"] == 0
        conflicted = replace(shown, creative_digest=OTHER)
        row = self.f.wire(item, (shown, conflicted, coverage))
        self.assertEqual((row["state"], row["credited"], row["disputed"]), ("disputed", 0, 1))

    def test_report_idempotence_scope_and_no_cross_medium_audience_total(self):
        channel, site = obligation(), obligation(Medium.WEBSITE, 1)
        applied_both = (applied(channel), applied(site))
        measured = (playback(channel, "play", 0, 30), render(site, "render", 5))
        first = self.f.engine.reconcile(DRAFT, 1, (channel, site), applied_both, measured, as_of=AS_OF)
        self.assertEqual(first.fingerprint, self.f.engine.reconcile(
            DRAFT, 1, (site, channel), applied_both, tuple(reversed(measured)), as_of=AS_OF
        ).fingerprint)
        self.assertNotIn("unique", first.to_wire())
        with self.assertRaises(PermissionError):
            self.f.engine.reconcile(replace(DRAFT, tenant="other"), 1, (channel,), (), (), as_of=AS_OF)
        with self.assertRaises(ContractError):
            self.f.engine.reconcile(DRAFT, 1, (channel, channel), (), (), as_of=AS_OF)

    def test_review_only_make_good_and_credit_keep_same_digest_on_retry(self):
        item = obligation()
        frozen = playback(item, "known-miss", 0, 20, state=PlaybackState.FROZEN)
        report = self.f.results(item, (frozen,))
        authorized = set()
        remedies = RemedyReview(
            authorize=lambda s, r: s in {DRAFT, REVIEW} and r == 1,
            report_current=lambda s, item: item.fingerprint == report.fingerprint,
            evidence_current=lambda s, proof: proof.evidence_id not in self.f.revoked,
            replacement_current=lambda _, item, candidate: candidate.placement_id != "occupied",
            verified_terms=lambda _, item, terms: terms.evidence.evidence_id == "signed-credit",
            verify_review=lambda scope, pin, evidence: scope == REVIEW and pin in authorized,
        )
        terms = CreditTerms(item.binding.obligation, CREATIVE, 1, "EUR", 125, 1800, proof("signed-credit"))
        price = remedies.credit(DRAFT, report, terms)
        self.assertEqual(price.estimate_minor, 1800)
        authorized.add(price.digest)
        evidence = proof("finance-approval")
        self.assertEqual(remedies.review(REVIEW, report, price, evidence, terms=terms),
                         remedies.review(REVIEW, report, price, evidence, terms=terms))
        with self.assertRaises(PermissionError):
            remedies.review(DRAFT, report, price, evidence, terms=terms)
        with self.assertRaises(PermissionError):
            remedies.review(REVIEW, report, price, evidence, terms=replace(terms, maximum_minor=5000))
        candidate = Replacement("replacement", "r3", CREATIVE, Medium.CHANNEL, "FR", 20, proof("replacement-clearance"))
        alternative = remedies.replacement(DRAFT, report, item.binding.obligation, candidate)
        authorized.add(alternative.digest)
        self.assertEqual(remedies.review(REVIEW, report, alternative, proof("editorial-approval"))[
            "replacement_placement"], "replacement")
        with self.assertRaises(PermissionError):
            remedies.replacement(DRAFT, report, item.binding.obligation, replace(candidate, units=21))

    def test_versioned_fixture_intervals(self):
        data = json.loads(FIXTURE.read_text())
        self.assertEqual(data["schema_version"], "1")
        item = Obligation.parse(data["obligation"])
        for case in data["cases"]:
            with self.subTest(case=case["id"]):
                rows = tuple(playback(item, f"source-{index}", *row[:2], state=PlaybackState(row[2]))
                             for index, row in enumerate(case["intervals"], 1))
                report = self.f.wire(item, rows)
                self.assertEqual({key: report[key] for key in case["expected"]}, case["expected"])
