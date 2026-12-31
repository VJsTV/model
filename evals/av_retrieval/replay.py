"""Reproduce the clip retrieval comparison using synthetic evidence and vectors."""

from argparse import ArgumentParser
from contextlib import contextmanager, ExitStack
from dataclasses import asdict, replace
from hashlib import sha256
import json
from math import log2
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
import tracemalloc

from evals.av_analysis.replay import PIN, source_and_access
from vjstv.contracts import Visibility, require_version
from vjstv.embeddings import Artifact, Modality, Space, Vector
from vjstv.embeddings.index import Revocations, VectorIndex
from vjstv.media_assets import canonical_digest
from vjstv.retrieval import Authority, Claim, Clip, Field, Mode, Query, search

FIXTURE = Path(__file__).with_name("cases.v1.json")
_DIMENSIONS = (
    "geometry",
    "mapping",
    "responsive",
    "immersive",
    "coding",
    "spoken",
    "pulse",
    "grain",
    "background",
    "studio",
    "a",
    "b",
    "c",
    "d",
    "e",
    "f",
)
_SPACE = Space(
    "synthetic-vl", PIN, "1" * 64, len(_DIMENSIONS), (Modality.TEXT, Modality.IMAGE, Modality.VIDEO)
)
_AUDIO = Space("synthetic-audio", PIN, "2" * 64, len(_DIMENSIONS), (Modality.TEXT, Modality.AUDIO))
_MODES = {
    "lexical": Mode.LEXICAL,
    "exact_cosine": Mode.SEMANTIC,
    "sign_bucket": Mode.SEMANTIC,
    "hybrid": Mode.HYBRID,
}


def _distractor_rows(count):
    for number in range(count):
        seed = sha256(f"background-{number}".encode()).digest()
        terms = {"background": 2.0, "studio": 1.0}
        # Unrelated clips have one incidental feature and distinct small nuisance values.
        terms[_DIMENSIONS[seed[0] % 7]] = 0.15
        terms.update(
            {letter: (seed[index + 1] / 255 - 0.5) * 0.2 for index, letter in enumerate("abcdef")}
        )
        yield {
            "id": f"background-{number}",
            "recording": f"background-{number}",
            "ms": [0, 1000],
            "title": f"Calibration sample {number}",
            "text": "Offline synthetic capture",
            "feature": terms,
            "modality": ["video", "image", "text"][number % 3],
        }


def _vector(terms, *, audio=False, modality=Modality.TEXT):
    return Vector.unit(
        _AUDIO if audio else _SPACE, modality, tuple(terms.get(name, 0) for name in _DIMENSIONS)
    )


@contextmanager
def corpus(pack, distractors):
    clips, artifacts, binder, graph_claims = [], [], set(), {}
    authority = None
    with TemporaryDirectory(prefix="av-retrieval-") as directory, ExitStack() as stack:
        root = Path(directory)
        ledger = Revocations(root / "withdrawals.sqlite")
        stack.callback(ledger.close)
        index = VectorIndex(root / "vectors.sqlite", ledger)
        stack.callback(index.close)
        for row in (*pack["clips"], *_distractor_rows(distractors)):
            start, end = row["ms"]
            digest = canonical_digest(row)
            source, exemplar = source_and_access(end - start, digest, asset=digest, offset=start)
            proof = (
                replace(source.extraction, classification=Visibility.PRIVATE)
                if row.get("private")
                else source.extraction
            )
            source = replace(
                source,
                extraction=proof,
                segment=replace(
                    source.segment, segment_id=row["id"], recording_id=row["recording"]
                ),
            )
            if authority is None:
                access = replace(
                    exemplar,
                    evidence_allowed=lambda ref: ref.reviewed,
                    binding_allowed=lambda candidate, value: (candidate, value) in binder,
                )
                authority = Authority(access, lambda _: True, lambda *_: True, lambda *_: False)
            binder.add((source, digest))
            span = source.segment
            claims = [
                Claim(Field.TITLE, span, row["title"], (proof,)),
                Claim(Field.METADATA, span, row["text"], (proof,)),
            ]
            if "caption" in row:
                claims.append(Claim(Field.CAPTION, span, row["caption"], (proof,)))
            graph_claims[row["id"]] = tuple(
                Claim(Field.CATALOGUE, span, text, (proof,), facet)
                for facet, text in row.get("catalogue", [])
            )
            modality = Modality(row["modality"])
            clips.append(Clip(row["id"], source, digest, tuple(claims)))
            artifacts.append(
                Artifact(
                    source,
                    digest,
                    _vector(row["feature"], audio=modality is Modality.AUDIO, modality=modality),
                )
            )
            if row["id"] in {"facade", "grid", "dome", "reactive"}:
                text_digest = sha256(row["text"].encode()).hexdigest()
                binder.add((source, text_digest))
                artifacts.append(Artifact(source, text_digest, _vector(row["feature"])))
        index.replace(tuple(artifacts), authority.media, expected_generation=0)
        yield (
            index,
            tuple(clips),
            authority,
            lambda clip: graph_claims[clip.id],
            {
                "vector_count": len(artifacts),
                "logical_vector_bytes": len(artifacts) * len(_DIMENSIONS) * 8,
                "vector_database_bytes": (root / "vectors.sqlite").stat().st_size,
                "revocation_database_bytes": (root / "withdrawals.sqlite").stat().st_size,
                "fixture_catalogue_json_bytes": len(
                    json.dumps([asdict(clip) for clip in clips]).encode()
                ),
            },
        )


def _query(row, mode, k):
    terms = row.get("feature")
    vectors = (
        (
            _vector(
                terms,
                audio=row.get("audio", False),
                modality=Modality.AUDIO if row.get("audio") else Modality.TEXT,
            ),
        )
        if terms
        else ()
    )
    return Query(
        row.get("text"),
        vectors,
        intent=Modality(row["intent"]) if "intent" in row else None,
        limit=k,
        mode=_MODES[mode],
        approximate_budget=20 if mode == "sign_bucket" else None,
    )


def _iou(actual, start, end):
    return max(0, min(actual.end_ms, end) - max(actual.start_ms, start)) / (
        max(actual.end_ms, end) - min(actual.start_ms, start)
    )


def _score(row, results, recordings, k):
    # Alternate edits of one recording are one relevance target, even when both were returned.
    expected = {}
    for key, (grade, start, end) in row["relevant"].items():
        recording = recordings[key]
        expected[recording] = (max(grade, expected.get(recording, (0, start, end))[0]), start, end)
    grades, found, intersections = [], set(), []
    for hit in results.hits:
        item = expected.get(hit.segment.recording_id)
        overlap = _iou(hit.segment, *item[1:]) if item else 0
        record = hit.segment.recording_id
        matched = bool(item and overlap >= 0.5 and record not in found)
        grades.append(item[0] if matched else 0)
        if matched:
            found.add(record)
            intersections.append(overlap)
    dcg = sum((2**grade - 1) / log2(i + 2) for i, grade in enumerate(grades))
    max_dcg = sum(
        (2**grade - 1) / log2(i + 2)
        for i, grade in enumerate(
            sorted((parts[0] for parts in expected.values()), reverse=True)[:k]
        )
    )
    return {
        "case": row["id"],
        "hits": [hit.clip_id for hit in results.hits],
        "recall": len(found) / len(expected) if expected else None,
        "ndcg": dcg / max_dcg if max_dcg else None,
        "mean_hit_time_iou": sum(intersections) / len(intersections) if intersections else None,
        "negative_case_pass": not results.hits if not expected else None,
    }


def _mean(values):
    numeric = [value for value in values if value is not None]
    return round(sum(numeric) / len(numeric), 5) if numeric else None


def replay(*, distractors=54, rounds=3, k=3):
    if not 0 <= distractors <= 500 or not 1 <= rounds <= 10 or not 1 <= k <= 10:
        raise ValueError("invalid bounded benchmark configuration")
    pack = json.loads(FIXTURE.read_bytes())
    require_version(pack["schema_version"])
    runs = {}
    with corpus(pack, distractors) as (index, clips, authority, graph, storage):
        recordings = {clip.id: clip.source.segment.recording_id for clip in clips}
        for mode in _MODES:
            cases = [(row, _query(row, mode, k)) for row in pack["queries"]]
            measured = []
            retained = []
            for cycle in range(rounds):
                for row, query in cases:
                    start = perf_counter()
                    found = search(index, clips, query, authority, catalogue_claims=graph)
                    measured.append((perf_counter() - start) * 1000)
                    if cycle == 0:
                        retained.append(_score(row, found, recordings, k))
            tracemalloc.start()
            try:
                for _, query in cases:
                    search(index, clips, query, authority, catalogue_claims=graph)
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            measured.sort()
            runs[mode] = {
                "recall_at_k": _mean([item["recall"] for item in retained]),
                "ndcg_at_k": _mean([item["ndcg"] for item in retained]),
                "mean_hit_time_iou": _mean([item["mean_hit_time_iou"] for item in retained]),
                "negative_cases_passed": sum(
                    item["negative_case_pass"] is True for item in retained
                ),
                "median_query_ms": round(median(measured), 3),
                "p95_query_ms": round(measured[(95 * len(measured) + 99) // 100 - 1], 3),
                "peak_traced_python_bytes": peak,
                "cases": retained,
            }
    return {
        "schema_version": "1",
        "fixture_digest": canonical_digest(pack),
        "distractors": distractors,
        "rounds": rounds,
        "k": k,
        "time_iou_threshold": 0.5,
        "storage": storage,
        "runs": runs,
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--distractors", type=int, default=54)
    args = parser.parse_args()
    print(json.dumps(replay(rounds=args.rounds, distractors=args.distractors), indent=2))
