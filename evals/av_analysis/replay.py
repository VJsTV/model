"""Reproduce synthetic visual and timed-speech contract comparisons locally."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import struct
import unicodedata

from vjstv.audio import PCM, SpeechRegion, Utterance, analyse as audio_analyse
from vjstv.contracts import Decision, EvidenceRef, Visibility, require_version
from vjstv.media import Segment
from vjstv.media_assets import canonical_digest
from vjstv.rights import (
    Rightsholder,
    RightsAction,
    RightsLayer,
    RightsScope,
    RightsUse,
    RenditionRights,
    RightsTerm,
)
from vjstv.rights_policy import RightsEngine, RightsPolicy
from vjstv.scenes import Frame, analyse, batch_digest
from vjstv.timed_media import Access, ModelPin, PURPOSE, ROUTE, Source

FIXTURE = Path(__file__).with_name("cases.v1.json")
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
REF = EvidenceRef("synthetic-analysis", "v1", "fixture:signals", Visibility.PUBLIC, True)
PIN = ModelPin("fixture-timed-speech", "2" * 64, REF)
CANDIDATES = {
    "whisper-turbo": "requires_approved_artifact_and_timed_speech_evaluation",
    "parakeet-v3": "requires_approved_artifact_and_transducer_adapter",
    "qwen3-vl-8b": "requires_approved_artifact_and_vision_evaluation",
    "qwen3-vl-2b": "requires_approved_artifact_and_vision_evaluation",
    "clap-htsat": "requires_approved_artifact_and_audio_event_adapter",
}


def source_and_access(duration, digest, *, asset="1" * 64, offset=0, extra_digests=()):
    scope = RightsScope(
        "fixture-studio", "edition", "proxy", "r1", ROUTE, RightsAction.ANALYZE, PURPOSE
    )
    holder = Rightsholder(RightsLayer.CREATOR, "fixture-person")
    rendition = RenditionRights(
        *scope.rendition, (holder,), frozenset(set(RightsLayer) - {holder.layer}), (REF,)
    )
    terms = tuple(
        RightsTerm(
            holder,
            replace(scope, action=action),
            "rights",
            "r1",
            Decision.ALLOW,
            frozenset({"US"}),
            NOW - timedelta(days=1),
            NOW + timedelta(days=1),
            (REF,),
        )
        for action in (RightsAction.ANALYZE, RightsAction.TRANSCRIBE, RightsAction.EDIT)
    )
    policy = RightsPolicy(1, "r1", (rendition,), terms)
    engine = RightsEngine(
        lambda: policy,
        lambda: policy.head,
        admit_evidence=lambda *_: True,
        verify_consent_review=lambda _: False,
    )
    source = Source(
        Segment("fixture-segment", "fixture-recording", offset, offset + duration),
        asset,
        REF,
        RightsUse(scope, "US", "r1"),
    )
    access = Access(
        engine,
        lambda received: received == REF,
        lambda item, checksum: item == source and checksum in (digest, *extra_digests),
        lambda pin, _: pin == PIN,
        lambda: NOW,
    )
    return source, access


def make_frames(row):
    palette = {"red": (230, 15, 20), "green": (15, 230, 25), "white": (255, 255, 255)}
    samples = []
    for index, name in enumerate(row["frames"]):
        if name in ("grid", "inverse"):
            pixels = bytes(
                value
                for pixel in range(16)
                for value in (255 * ((pixel + int(name == "inverse")) % 2),) * 3
            )
        else:
            gray = (
                20
                if name == "low"
                else 45
                if name == "high"
                else int(name[4:])
                if name.startswith("gray")
                else 0
            )
            pixels = bytes(palette.get(name, (gray,) * 3)) * 16
        samples.append(Frame(index * row["step_ms"], 4, 4, pixels))
    return tuple(samples)


def boundary_matches(expected, actual, tolerance):
    pairs = sorted(
        (abs(ref - found), i, j)
        for i, ref in enumerate(expected)
        for j, found in enumerate(actual)
        if abs(ref - found) <= tolerance
    )
    left, right, error = set(), set(), []
    for distance, i, j in pairs:
        if i not in left and j not in right:
            left.add(i)
            right.add(j)
            error.append(distance)
    return error


def _iou(first, second):
    return max(0, min(first[1], second[1]) - max(first[0], second[0])) / (
        max(first[1], second[1]) - min(first[0], second[0])
    )


def _edit_distance(expected, actual):
    row = list(range(len(actual) + 1))
    for index, token in enumerate(expected, 1):
        next_row = [index]
        for j, other in enumerate(actual, 1):
            next_row.append(min(row[j] + 1, next_row[-1] + 1, row[j - 1] + (token != other)))
        row = next_row
    return row[-1]


class FixtureSpeech:
    pin = PIN

    def __init__(self, rows):
        self.rows = {row["start_ms"]: row for row in rows}

    def transcribe(self, audio, region, source, cancelled):
        row = self.rows[region.start_ms]
        return (Utterance(0, audio.duration_ms, row["language"], 1.0, row["text"]),)


def evaluate_audio(rows, adapter):
    pcm = PCM(struct.pack("<h", 8000) * 16 * max(row["end_ms"] for row in rows))
    source, access = source_and_access(pcm.duration_ms, pcm.digest)
    report = audio_analyse(
        source,
        pcm,
        access,
        speech=adapter,
        regions=tuple(
            SpeechRegion(row["start_ms"], row["end_ms"], REF, row["language"]) for row in rows
        ),
    )
    return score_cues(rows, report)


def score_cues(rows, report, *, timing_window_ms=250):
    """Score approved timed adapter output against reference cue spans."""
    unused = set(range(len(report.cues)))
    scores = []
    for row in rows:
        eligible = [
            index
            for index in unused
            if report.cues[index].language == row["language"]
            and abs(report.cues[index].span.start_ms - row["start_ms"]) <= timing_window_ms
        ]
        best = min(
            eligible,
            key=lambda index: (abs(report.cues[index].span.start_ms - row["start_ms"]), index),
            default=None,
        )
        cue = report.cues[best] if best is not None else None
        if best is not None:
            unused.remove(best)
        tokenize = list if row["language"].startswith("ja") else str.split
        expected = tokenize(unicodedata.normalize("NFC", row["text"]).casefold())
        actual = tokenize(cue.text.casefold()) if cue else []
        scores.append(
            {
                "case": row["id"],
                "language": row["language"],
                "unit": "character" if tokenize is list else "word",
                "error_rate": _edit_distance(expected, actual) / len(expected),
                "start_error_ms": abs(cue.span.start_ms - row["start_ms"]) if cue else None,
                "end_error_ms": abs(cue.span.end_ms - row["end_ms"]) if cue else None,
            }
        )
    if unused:
        scores.append({"unmatched_output_cues": len(unused)})
    return scores


def evaluate():
    fixtures = json.loads(FIXTURE.read_bytes())
    require_version(fixtures["schema_version"])
    methods = {}
    tolerance = fixtures["tolerance_ms"]
    for method in ("histogram", "adaptive"):
        results, errors, expected_count, actual_count = [], [], 0, 0
        for row in fixtures["scenes"]:
            frames = make_frames(row)
            source, access = source_and_access(row["duration_ms"], batch_digest(frames))
            report = analyse(source, frames, access, method=method)
            actual = [
                shot.span.start_ms for shot in report.shots if shot.start_reason == "sampled_cut"
            ]
            expected = row["cuts_ms"]
            errors.extend(boundary_matches(expected, actual, tolerance))
            expected_count += len(expected)
            actual_count += len(actual)
            regions = [(chapter.span.start_ms, chapter.span.end_ms) for chapter in report.chapters]
            overlap = sum(
                max(_iou(ref, item) for item in regions) for ref in row["chapters_ms"]
            ) / len(row["chapters_ms"])
            results.append(
                {
                    "case": row["id"],
                    "domain": row["domain"],
                    "expected_ms": expected,
                    "observed_ms": actual,
                    "chapter_iou": round(overlap, 4),
                    "sampling_gap_ms": report.max_sample_gap_ms,
                }
            )
        methods[method] = {
            "boundary_f1": round(2 * len(errors) / (expected_count + actual_count), 4),
            "matched_cuts": len(errors),
            "predicted_cuts": actual_count,
            "mean_matched_error_ms": sum(errors) / len(errors) if errors else None,
            "cases": results,
        }
    captions = fixtures["captions"]
    return {
        "schema_version": "1",
        "fixture_digest": canonical_digest(fixtures),
        "boundary_tolerance_ms": tolerance,
        "visual_baselines": methods,
        "speech_adapter_fixture": evaluate_audio(captions, FixtureSpeech(captions)),
        "model_status": {
            candidate: {"state": "unqualified", "reason": reason}
            for candidate, reason in CANDIDATES.items()
        },
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2, ensure_ascii=False))
