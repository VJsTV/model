"""Deterministic point-in-time comparison on independently reviewed slates."""
from collections import Counter, defaultdict
from math import log2

from ..contracts import ContractError
from .agent_contracts import count, instant
from .outcomes import Dataset, Reason


def split(dataset: Dataset, cutoff):
    cutoff = instant(cutoff)
    if cutoff >= dataset.as_of:
        raise ContractError("holdout cutoff must precede the rebuild")
    calibration, holdout = [], []
    for row in dataset.examples:
        if row.feedback is None or row.label is None:
            continue
        target = calibration if instant(row.feedback.decided_at) < cutoff else holdout
        target.append(row)
    train_groups = {group for row in calibration for group in row.groups}
    test_groups = {group for row in holdout for group in row.groups}
    if train_groups & test_groups:
        raise ContractError("artist, project, organization, edition, campaign or slate leaks across the split")
    if any(instant(row.feedback.reviewed_at) >= cutoff for row in calibration):
        raise ContractError("calibration reviews must have been available at the cutoff")
    return tuple(calibration), tuple(holdout)


def _metrics(groups, score):
    recall, ndcg = [], []
    false_answer = false_refusal = positive = negative = 0
    for rows in groups.values():
        hits = sum(row.label for row in rows)
        ranked = sorted(rows, key=lambda row: (-score(row.exposure), row.exposure.id))
        if hits:
            top = ranked[:5]
            recall.append(sum(row.label for row in top) / hits)
            ideal = sum(1 / log2(index + 2) for index in range(min(5, hits)))
            dcg = sum(row.label / log2(index + 2) for index, row in enumerate(top))
            ndcg.append(dcg / ideal)
        for row in rows:
            predicted = score(row.exposure) >= 55
            if row.label:
                positive += 1
                false_refusal += not predicted
            else:
                negative += 1
                false_answer += predicted
    return {
        "recall_at_5": round(sum(recall) / len(recall), 6) if recall else None,
        "ndcg_at_5": round(sum(ndcg) / len(ndcg), 6) if ndcg else None,
        "slates_with_reviewed_positive": len(recall), "reviewed_positives": positive,
        "reviewed_negatives": negative, "false_positive_recommendations": false_answer,
        "false_negative_recommendations": false_refusal,
    }


def _coverage(rows):
    eligible = [row for row in rows if row.exposure.eligible]
    shown = [row for row in eligible if row.exposure.shown_rank is not None]
    cold = [row for row in eligible if row.exposure.cold_start]
    cold_shown = [row for row in cold if row.exposure.shown_rank is not None]
    by_artist = Counter(row.exposure.artist for row in shown)
    return {
        "eligible": len(eligible), "shown": len(shown), "unshown": len(eligible) - len(shown),
        "unknown_label": sum(row.label is None for row in eligible),
        "cold_start_eligible": len(cold), "cold_start_shown": len(cold_shown),
        "cold_start_exposure_fraction": round(len(cold_shown) / len(cold), 6) if cold else None,
        "distinct_shown_artists": len(by_artist),
        "top_artist_exposure_fraction": round(max(by_artist.values()) / len(shown), 6) if shown else None,
    }


def evaluate(dataset: Dataset, cutoff, *, minimum_category_size=3):
    """Use only judged candidates for ranking scores and report coverage separately."""
    count(minimum_category_size, 1000)
    calibration, holdout = split(dataset, cutoff)
    groups = defaultdict(list)
    for row in holdout:
        groups[row.exposure.scope.tenant, row.exposure.slate].append(row)
    categories = Counter(row.feedback.reason.value for row in dataset.examples
                         if row.feedback is not None and row.feedback.reason is not Reason.UNKNOWN)
    disclosed = {name: total for name, total in sorted(categories.items()) if total >= minimum_category_size}
    return {
        "schema_version": "1", "kind": "reviewed_matching_replay", "dataset_digest": dataset.fingerprint,
        "cutoff": instant(cutoff).isoformat(), "calibration_labels": len(calibration), "holdout_labels": len(holdout),
        "holdout_slates": len(groups), "coverage": _coverage(dataset.examples),
        "review_reason_counts": disclosed,
        "suppressed_small_category_count": len(set(categories) - disclosed.keys()),
        "exclusions": dict(dataset.exclusions),
        "baseline_retrieval": _metrics(groups, lambda row: row.retrieval_score),
        "verified_fit_rerank": _metrics(groups, lambda row: (row.retrieval_score + row.verified_fit) // 2),
        "learned_reranker": "NOT_EXECUTED", "release_decision": "independent_review_required",
    }
