"""Reproduce synthetic timed delivery cases, website metrics and a reviewed credit draft."""
import json

from test_sponsor_delivery import (
    AS_OF, DRAFT, FIXTURE, REVIEW, Fixture, Medium, applied, obligation, playback, proof, render,
)
from vjstv.partnerships.delivery import Obligation, PlaybackState
from vjstv.partnerships.delivery_remedies import CreditTerms, RemedyReview


def run():
    data = json.loads(FIXTURE.read_text())
    f = Fixture()
    item = Obligation.parse(data["obligation"])
    cases = {}
    for case in data["cases"]:
        rows = tuple(playback(item, f"source-{index}", *row[:2], state=PlaybackState(row[2]))
                     for index, row in enumerate(case["intervals"], 1))
        report = f.wire(item, rows)
        if {key: report[key] for key in case["expected"]} != case["expected"]:
            raise AssertionError(f"delivery result differed from fixture {case['id']}")
        cases[case["id"]] = report
    page = obligation(Medium.WEBSITE, 2)
    duplicate = render(page, "page-a", 5, viewable=True)
    measured = render(page, "page-b", 6, event="render-2", viewable=False)
    report = f.engine.reconcile(DRAFT, 1, (item, page), (applied(item), applied(page)),
                                (playback(item, "frozen", 0, 20, state=PlaybackState.FROZEN),
                                 duplicate, duplicate, measured), as_of=AS_OF)
    remedies = RemedyReview(
        authorize=lambda scope, revision: scope in {DRAFT, REVIEW} and revision == 1,
        report_current=lambda scope, candidate: candidate.fingerprint == report.fingerprint,
        evidence_current=lambda *_: True, replacement_current=lambda *_: False,
        verified_terms=lambda *_: True, verify_review=lambda *_: True,
    )
    terms = CreditTerms(item.binding.obligation, item.creative_digest, 1, "EUR", 125, 1800, proof("synthetic-terms"))
    estimate = remedies.credit(DRAFT, report, terms)
    review = remedies.review(REVIEW, report, estimate, proof("independent-review"), terms=terms)
    assert review == remedies.review(REVIEW, report, estimate, proof("independent-review"), terms=terms)
    return {"schema_version": "1", "fixture": "synthetic_sponsor_delivery", "timed_cases": cases,
            "sponsor_report": report.to_wire(), "reviewed_credit_proposal": review, "duplicate_review_invariant": True}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
