"""Reproduce the synthetic outcome-quality comparison, then withdraw one source."""
import json
from pathlib import Path

from vjstv.agency.agent_contracts import timestamp
from vjstv.agency.outcomes import Access, Exposure, Feedback, OutcomeStore
from vjstv.agency.outcome_replay import evaluate
from vjstv.contracts import require_version


FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "agency" / "reviewed-outcomes.v1.json"


def replay():
    raw = json.loads(FIXTURE.read_text())
    require_version(raw["schema_version"])
    exposures = tuple(Exposure.parse(item) for item in raw["exposures"])
    feedback = tuple(Feedback.parse(item) for item in raw["feedback"])
    as_of = timestamp(raw["as_of"])
    cutoff = timestamp(raw["cutoff"])
    scopes = tuple(dict.fromkeys(row.scope for row in exposures))
    revoked = set()
    scope_by_id = {row.id: row.scope for row in exposures}
    store = OutcomeStore(
        authorize=lambda actor, scope, action: scope in scopes and (
            actor == "outcome-reviewer" if action is Access.REVIEW_OUTCOME else actor == "synthetic-analyst"
        ),
        evidence_current=lambda _, ref: ref.reviewed, verify_review=lambda _, exp, row: (
            row.evidence.evidence_id == f"signoff-{exp.id}-{row.revision}"
        ), withdrawn=lambda _, row: row.id in revoked, clock=lambda: as_of,
        verify_completion=lambda _, row, feedback: feedback.completion_evidence.evidence_id == f"accepted-{row.id}",
    )
    try:
        for exposure in exposures:
            store.record("synthetic-analyst", exposure)
        for review in feedback:
            store.review("outcome-reviewer", scope_by_id[review.exposure_id], review)
        data = store.rebuild("synthetic-analyst", scopes, as_of=as_of)
        first = evaluate(data, cutoff)
        expected = raw["expected"]
        if (first["calibration_labels"], first["holdout_labels"], first["coverage"]["unshown"]) != (
            expected["calibration_labels"], expected["holdout_labels"], expected["unshown"],
        ):
            raise AssertionError("unexpected synthetic review coverage")
        revoked.add("cold-good")
        second = evaluate(store.rebuild("synthetic-analyst", scopes, as_of=as_of), cutoff)
        if first["dataset_digest"] == second["dataset_digest"] or second["holdout_labels"] != first["holdout_labels"] - 1:
            raise AssertionError("withdrawal failed to remove the source example")
        return {"schema_version": "1", "fixture": "synthetic_reviewed_outcomes", "initial": first,
                "after_withdrawal": second}
    finally:
        store.close()


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
