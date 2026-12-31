"""Reproduce the synthetic prospect, clearance, redaction and withdrawal results."""
import json
from dataclasses import replace
from pathlib import Path

from test_brand_clearance import Fixture, SCOPE, NOW, proof
from test_brand_prospects import Fixture as ProspectFixture, FIT
from vjstv.partnerships.brands import Catalogue, Intent, Programme
from vjstv.partnerships.clearance import Creative, DraftRegister, LinkedKind, Use, Veto


FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "partnerships"


def run():
    data = json.loads((FIXTURES / "prospects.v1.json").read_text())
    prospects = ProspectFixture()
    prospects.catalogue = Catalogue.parse(data["catalogue"])
    ranked = prospects.prospects.rank(SCOPE, FIT)
    observed = [{"brand_id": row["brand_id"], "intent": row["intent"], "score": row["score"]}
                for row in ranked["prospects"]]
    if observed != data["expected"]:
        raise AssertionError("unexpected synthetic prospect rankings")
    concepts = prospects.prospects.programming(SCOPE, "campaign", 1, (
        Programme("synthetic-performance", "fixture-r1", FIT, (proof("programme"),)),
    ))
    historical = [row for row in observed if row["intent"] == Intent.SPECULATIVE.value]
    if not historical or len(concepts["suggestions"]) != 1:
        raise AssertionError("historical inference or programme routing differed from the fixture")
    cases = json.loads((FIXTURES / "clearance-cases.v1.json").read_text())
    assessments = []
    for case in cases["cases"]:
        f = Fixture()
        item = Creative.parse(cases["creative"])
        mutation = case["mutation"]
        if mutation == "no_disclosure":
            item = replace(item, disclosure=None)
        elif mutation == "edited":
            item = replace(item, use=Use.EDITED_EXCERPT)
        elif mutation == "veto":
            f.review(vetoes=(Veto("artist-a", NOW, proof("artist-veto", private=True)),))
        elif mutation == "lost_approval":
            f.review(approvals=f.review_state.approvals[:-1])
        elif mutation != "none":
            raise ValueError("unrecognized synthetic mutation")
        decision = f.evaluate(item)
        if decision.code.value != case["expected"]:
            raise AssertionError(f"unexpected clearance result for {case['id']}")
        assessments.append({"case": case["id"], "decision": decision.result.value, "code": decision.code.value})
    f = Fixture()
    drafts = DraftRegister(f.engine)
    for key, kind in (("offer", LinkedKind.PROPOSAL), ("staged", LinkedKind.STAGED_ITEM)):
        if drafts.link(SCOPE, key, kind, f.creative)["status"] != "draft_for_human_review":
            raise AssertionError("fixture draft failed baseline clearance")
    f.review(vetoes=(Veto("artist-a", NOW, proof("artist-veto", private=True)),))
    invalidated = drafts.invalidate(SCOPE)
    if invalidated != ("offer", "staged"):
        raise AssertionError("artist veto did not invalidate both dependent drafts")
    return {"schema_version": "1", "fixture_kind": "synthetic_development_replay", "ranked_prospects": observed,
            "sponsored_concepts": len(concepts["suggestions"]), "clearance_cases": assessments,
            "linked_items_invalidated": len(invalidated), "learned_model": "NOT_EXECUTED"}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
