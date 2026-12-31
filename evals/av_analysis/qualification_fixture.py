"""Reproduce the candidate measurement contract with synthetic Unix broker bundles."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from threading import Thread

from vjstv.audio import PCM, SpeechRegion
from vjstv.inference.broker import Broker
from vjstv.inference.client import Route, Router
from vjstv.inference.manifest import Bundle, Manifest
from vjstv.scenes import Frame, VisionDraft
from vjstv.timed_media import ModelPin, PURPOSE

from .qualification import (
    Candidate,
    Case,
    ReferenceCue,
    SpeechSample,
    Suite,
    VisionSample,
    run_comparison,
)
from .replay import REF, source_and_access

_REAL_CANDIDATES = (
    Candidate("whisper-turbo", "speech", blocked_reason="approved_bundle_and_route_unavailable"),
    Candidate(
        "parakeet-v3", "speech", blocked_reason="approved_bundle_and_transducer_route_unavailable"
    ),
    Candidate("qwen3-vl-8b", "vision", blocked_reason="approved_bundle_and_route_unavailable"),
    Candidate("qwen3-vl-2b", "vision", blocked_reason="approved_bundle_and_route_unavailable"),
    Candidate(
        "clap-htsat",
        "audio_embedding",
        blocked_reason="approved_bundle_and_event_adapter_unavailable",
    ),
)


def fixture_suite():
    pairs = []

    def make_case(case_id, domain, duration, sample):
        source, access = source_and_access(duration, sample.digest)
        source = replace(source, asset_sha256=sample.digest)
        pairs.append((Case(case_id, domain, source, REF, sample), access))

    for number, (language, text, domain) in enumerate(
        (
            ("es", "Hola luz", "audiovisual_concert"),
            ("ja", "光です", "experimental_installation"),
        ),
        1,
    ):
        signal = PCM(struct.pack("<h", 6000 * number) * 16000)
        sample = SpeechSample(
            signal,
            (SpeechRegion(0, 1000, REF, language),),
            (ReferenceCue(0, 1000, language, text),),
        )
        make_case(f"{language}-review", domain, 1000, sample)
    make_case("silent-set", "vj_performance", 1000, SpeechSample(PCM(bytes(32000)), (), ()))
    make_case(
        "steady-nonspeech",
        "abstract_visuals",
        1000,
        SpeechSample(PCM(struct.pack("<hh", 3500, -3500) * 8000), (), ()),
    )

    letters = ("#.. ### #.#", "#.. #.# #.#", "#.. #.# .#.", "#.. #.# #.#", "### ### #.#")
    rgb = bytes(
        channel for line in letters for char in line for channel in (255 if char == "#" else 0,) * 3
    )
    signage = Frame(200, len(letters[0]), len(letters), rgb)
    make_case(
        "fixture-sign",
        "projection_mapping",
        1000,
        VisionSample((signage,), 0, VisionDraft("visible_text", "LOX")),
    )
    shapes = Frame(200, 8, 8, bytes((50, 20, 200)) * 64)
    make_case(
        "abstract-geometry",
        "digital_art",
        1000,
        VisionSample((shapes,), 0, VisionDraft("geometric_shapes")),
    )

    suite = Suite(tuple(case for case, _ in pairs), REF, synthetic=True)
    by_source = {case.source: case.input_sha256 for case, _ in pairs}
    # All fixtures share the same synthetic rights profiles. Bind the exact bytes
    # for each case even when its edition and interval match another fixture.
    access = replace(
        pairs[0][1],
        binding_allowed=lambda source, digest: by_source.get(source) == digest,
        model_allowed=lambda pin, _: pin.license_review == REF
        and pin.candidate.startswith("fixture-"),
    )
    return suite, access


def _bundle(root, model_id, modality, output):
    root.mkdir()
    prompt = (
        "Transcribe the admitted speech window in its original language."
        if modality == "speech"
        else "Describe visible shapes or text only. Set tag to geometric_shapes, visible_text, "
        "figure_like_shapes, or unclassified. Give literal visible_text or use the word none."
    )
    files = {
        "vectors.json": json.dumps({prompt: {"output": output}}).encode(),
        "LICENSE": b"Synthetic fixture for local evaluation.",
    }
    for path, data in files.items():
        (root / path).write_bytes(data)
    manifest = Manifest.parse(
        {
            "schema_version": "1",
            "model_id": model_id,
            "revision": "v1",
            "engine": "fixture",
            "target": "cpu",
            "model_path": ".",
            "capabilities": [modality],
            "purposes": [PURPOSE],
            "packages": {},
            "license_id": "LicenseRef-Synthetic",
            "license_review": REF.evidence_id,
            "quantization": "fixture",
            "files": [
                {
                    "path": path,
                    "size": len(blob),
                    "sha256": sha256(blob).hexdigest(),
                    "role": "fixture" if path.endswith(".json") else "license",
                }
                for path, blob in files.items()
            ],
            "limits": {
                "context_tokens": 4096,
                "output_tokens": 512,
                "timeout_ms": 1500,
                "cpu_threads": 1,
                "ram_mib": 256,
                "gpu_device": None,
                "gpu_memory_mib": 0,
                "gpu_fraction_percent": 0,
                "gpu_layers": 0,
            },
        }
    )
    return Bundle(root, manifest, manifest.digest)


@contextmanager
def local_fixture(directory):
    suite, access = fixture_suite()
    recorded = (
        ("fixture-speech", "speech", "Hola luz"),
        (
            "fixture-vision",
            "vision",
            json.dumps(
                {
                    "output": {"tag": "visible_text", "visible_text": "LOX"},
                    "calls": [],
                }
            ),
        ),
        ("fixture-speech-alt", "speech", "光です"),
        (
            "fixture-vision-alt",
            "vision",
            json.dumps(
                {
                    "output": {"tag": "geometric_shapes", "visible_text": "none"},
                    "calls": [],
                }
            ),
        ),
    )
    with ExitStack() as stack:
        candidates = []
        for model_id, modality, output in recorded:
            bundle = _bundle(directory / model_id, model_id, modality, output)
            manifest = bundle.manifest
            socket = directory / f"{model_id}.sock"
            broker = Broker(socket, bundle, enabled=lambda: True, approved=lambda _: True)

            def cleanup(server, thread):
                server.close()
                thread.join(2)

            thread = Thread(target=broker.serve, daemon=True)
            stack.callback(cleanup, broker, thread)
            thread.start()
            router = Router(
                (Route(manifest, socket, modality, PURPOSE),),
                admitted=lambda _: True,
                enabled=lambda: True,
            )
            candidates.append(
                Candidate(
                    model_id,
                    modality,
                    router,
                    ModelPin(
                        model_id,
                        manifest.digest.removeprefix("sha256:"),
                        REF,
                    ),
                )
            )
        yield suite, access, (*candidates, *_REAL_CANDIDATES)


def demo():
    with (
        TemporaryDirectory(prefix="av-qualification-") as directory,
        local_fixture(Path(directory).resolve()) as fixture,
    ):
        suite, access, candidates = fixture
        return run_comparison(
            suite,
            candidates,
            access,
            suite_allowed=lambda digest, ref: digest == suite.digest and ref == REF,
        )


if __name__ == "__main__":
    print(json.dumps(demo(), ensure_ascii=False, indent=2))
