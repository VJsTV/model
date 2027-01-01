"""Common independent evaluation metrics with explicit denominators."""

from math import log2


def rate(correct, total):
    return {"correct": correct, "total": total, "rate": correct / total if total else None}


def ranking(judgments, executions):
    total, recalled, ndcgs, evaluated = 0, 0, [], 0
    for case, relevant in judgments.items():
        if not relevant:
            continue
        ranked = executions[case].ranked[:5]
        unique = set(ranked)
        if len(unique) != len(ranked):
            raise ValueError("duplicate candidate in ranking")
        total += len(relevant)
        recalled += len(unique & relevant.keys())
        ideal = sorted(relevant.values(), reverse=True)[:5]
        gain = sum((2 ** relevant.get(key, 0) - 1) / log2(index + 2) for index, key in enumerate(ranked))
        best = sum((2**grade - 1) / log2(index + 2) for index, grade in enumerate(ideal))
        ndcgs.append(gain / best)
        evaluated += 1
    return {"recall_at_5": rate(recalled, total), "ndcg_at_5": sum(ndcgs) / evaluated if evaluated else None,
            "evaluated_slates": evaluated, "no_positive_slates": sum(not row for row in judgments.values())}
