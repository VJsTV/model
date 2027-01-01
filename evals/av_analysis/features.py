"""Evaluate measured visual properties on original local synthetic stimuli."""

from argparse import ArgumentParser
import json
from pathlib import Path
from random import Random
import resource
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from vjstv.audio import analyse as analyse_audio
from vjstv.contracts import require_version
from vjstv.media_assets import canonical_digest
from vjstv.scenes import Frame, analyse, batch_digest
from vjstv.scenes.features import measure
from .replay import source_and_access

FIXTURE = Path(__file__).with_name("visual-features.v1.json")


def make_frames(case):
    width, height = 32, 24
    rng = Random(31)
    texture = [[rng.randrange(25, 235) for _ in range(width)] for _ in range(height)]

    def level(x, y, frame):
        match case["stimulus"]:
            case "texture":
                return texture[(y - frame * case["dy"]) % height][(x - frame * case["dx"]) % width]
            case "grid":
                return 25 + 205 * ((x // 2 + y // 2) % 2)
            case "flash_bands":
                return 255 if frame == 1 else 25 + 190 * (x // 2 % 2)
            case "vertical_split":
                return 25 + 205 * (x >= width // 2)
            case "horizontal_split":
                return 25 + 205 * (y >= height // 2)
            case "field":
                return 40
            case _:
                raise ValueError("unknown synthetic visual stimulus")

    return tuple(Frame(index * 200, width, height,
                       bytes(value for y in range(height) for x in range(width)
                             for value in (level(x, y, index),) * 3))
                 for index in range(3))


def _isolated():
    from dataclasses import replace
    from test_offline_media_worker import native_fixture

    from vjstv.processing import Container, Processor, inspect_bytes
    from vjstv.processing.worker import Worker
    from vjstv.scenes.extract import extract

    with TemporaryDirectory(prefix="vjstv-av-fixture-") as directory:
        tools, path = native_fixture(Path(directory))
        with path.open("rb") as stream:
            expected = inspect_bytes(stream, 1024 * 1024, lambda: None)
            source, access = source_and_access(1000, expected.sha256, asset=expected.sha256)
            access = replace(access, binding_allowed=lambda candidate, _: candidate == source)
            start = perf_counter()
            frames, audio = extract(Processor(Worker(tools)), stream, source, expected, Container.ISO_BMFF,
                                    access, scratch_directory=directory)
            report = measure(source, frames, analyse(source, frames, access), access)
            audio_report = analyse_audio(source, audio, access)
            elapsed = perf_counter() - start
        return {"elapsed_ms": elapsed * 1000, "sampled_frames": len(report.composition),
                "source_seconds_per_wall_second": 1 / elapsed,
                "audio_events": [event.label for event in audio_report.events],
                "timed_artifact": report.to_wire()}


def evaluate(samples=1, *, isolated=False):
    fixture = json.loads(FIXTURE.read_bytes())
    require_version(fixture["schema_version"])
    cases, frames_count, elapsed = [], 0, 0.0
    for case in fixture["cases"]:
        frames = make_frames(case)
        source, access = source_and_access(600, batch_digest(frames))
        for _ in range(samples):
            start = perf_counter()
            report = measure(source, frames, analyse(source, frames, access), access)
            elapsed += perf_counter() - start
            frames_count += len(frames)
        directions = [(item.dx_pixels, item.dy_pixels) for item in report.motion]
        expected = (case["dx"], case["dy"]) if "dx" in case else None
        cases.append({"id": case["id"], "fixture_context": case["context"],
                      "pattern": report.composition[0].pattern, "expected_pattern": case["pattern"],
                      "flow_pixels": directions, "expected_flow_pixels": expected,
                      "flow_correct": None if expected is None else bool(directions)
                      and all(pair == expected for pair in directions)})
    native = _isolated() if isolated else None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {"schema_version": "1", "fixture_digest": canonical_digest(fixture), "samples": samples,
            "pattern_correct": sum(row["pattern"] == row["expected_pattern"] for row in cases),
            "flow_correct": sum(row["flow_correct"] is True for row in cases),
            "flow_cases": sum(row["flow_correct"] is not None for row in cases), "cases": cases,
            "frames_per_second": frames_count / elapsed,
            "supervisor_peak_rss_bytes": peak if sys.platform == "darwin" else peak * 1024,
            "isolated_generated_media": native, "neural_models": "not_executed"}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=3, choices=range(1, 21), metavar="1-20")
    parser.add_argument("--isolated-fixture", action="store_true",
                        help="also decode locally generated media through the confined FFmpeg fixture")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.samples, isolated=args.isolated_fixture), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
