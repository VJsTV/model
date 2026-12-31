from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from evals.av_analysis.replay import PIN, evaluate, make_frames, source_and_access
from test_offline_media_worker import native_fixture
from test_inference_broker import fixture_manifest
from vjstv.audio import BrokerSpeech, PCM, SpeechRegion
from vjstv.audio import analyse as audio_analyse
from vjstv.contracts import ContractError
from vjstv.processing import Container, Processor, inspect_bytes
from vjstv.processing.worker import Worker
from vjstv.inference.broker import Broker
from vjstv.inference.client import Route, Router
from vjstv.inference.manifest import Bundle, Manifest
from vjstv.scenes import BrokerVision, VisionDraft, analyse, batch_digest
from vjstv.scenes.extract import extract
from vjstv.timed_media import PURPOSE


class SceneTests(unittest.TestCase):
    def test_public_speech_and_vision_use_the_actual_local_broker_wire(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        model = root / "fixture"
        vision = json.dumps(
            {"output": {"tag": "geometric_shapes", "visible_text": "none"}, "calls": []}
        )
        config = fixture_manifest(
            model,
            {
                "Transcribe the admitted speech window in its original language.": {
                    "output": "Hola luz"
                },
                "Describe visible shapes or text only. Set tag to geometric_shapes, visible_text, "
                "figure_like_shapes, or unclassified. Give literal visible_text or use the word none.": {
                    "output": vision
                },
            },
        )
        config["purposes"].append(PURPOSE)
        manifest = Manifest.parse(config)
        socket = root / "analysis.sock"
        broker = Broker(
            socket,
            Bundle(model, manifest, manifest.digest),
            enabled=lambda: True,
            approved=lambda _: True,
        )
        runner = Thread(target=broker.serve, daemon=True)
        runner.start()
        self.addCleanup(runner.join, 2)
        self.addCleanup(broker.close)
        router = Router(
            tuple(
                Route(manifest, socket, capability, PURPOSE) for capability in ("speech", "vision")
            ),
            admitted=lambda _: True,
            enabled=lambda: True,
        )
        pin = replace(PIN, manifest_sha256=manifest.digest.removeprefix("sha256:"))
        pcm = PCM(b"\x00\x20" * 16000)
        source, access = source_and_access(1000, pcm.digest)
        access = replace(access, model_allowed=lambda model, _: model == pin)
        audio = audio_analyse(
            source,
            pcm,
            access,
            speech=BrokerSpeech(router, pin),
            regions=(SpeechRegion(0, 1000, source.extraction, "es"),),
        )
        self.assertEqual(
            [(cue.text, cue.alignment) for cue in audio.cues], [("Hola luz", "window")]
        )
        frames = make_frames({"frames": ["red", "red"], "step_ms": 200})
        source, access = source_and_access(400, batch_digest(frames))
        access = replace(access, model_allowed=lambda model, _: model == pin)
        report = analyse(source, frames, access, vision=BrokerVision(router, pin))
        self.assertEqual([item.draft.tag for item in report.suggestions], ["geometric_shapes"])

    def test_judged_abstract_performance_cases(self):
        report = evaluate()
        self.assertEqual(len(report["visual_baselines"]["adaptive"]["cases"]), 6)
        self.assertGreater(
            report["visual_baselines"]["adaptive"]["boundary_f1"],
            report["visual_baselines"]["histogram"]["boundary_f1"],
        )
        self.assertTrue(all(case["error_rate"] == 0 for case in report["speech_adapter_fixture"]))
        self.assertTrue(
            all(model["state"] == "unqualified" for model in report["model_status"].values())
        )

    def test_gap_provenance_evidence_budget_and_terminal_partial_shot(self):
        frames = make_frames({"frames": ["red", "red", "green", "green"], "step_ms": 200})
        frames = (*frames[:2], replace(frames[2], at_ms=1000), replace(frames[3], at_ms=1200))
        source, access = source_and_access(1330, batch_digest(frames), offset=4000)
        report = analyse(source, frames, access, keyframe_budget=1)
        self.assertEqual(
            [shot.start_reason for shot in report.shots], ["source_start", "sampling_gap"]
        )
        self.assertEqual(report.sampling_gaps[0].start_ms, 4700)
        self.assertEqual(report.shots[-1].span.end_ms, 5330)
        self.assertEqual(sum(shot.keyframe is not None for shot in report.shots), 1)
        self.assertEqual(report.frame_measures[1].span.end_ms, 4700)
        with self.assertRaises(ContractError):
            analyse(source, (*frames[:2], frames[1]), access)
        with self.assertRaises(PermissionError):
            analyse(source, frames[:2], access)

    def test_draft_vision_remains_distinct_from_observations(self):
        class FixtureVision:
            pin = PIN

            def describe(self, frame, source, cancelled):
                return VisionDraft("visible_text", "synthetic letters")

        frames = make_frames({"frames": ["red", "green", "red"], "step_ms": 220})
        source, access = source_and_access(700, batch_digest(frames))
        result = analyse(source, frames, access, vision=FixtureVision())
        self.assertTrue(result.suggestions)
        self.assertTrue(all(item.status == "suggested" for item in result.suggestions))
        self.assertTrue(all(item.frame in result.frame_measures for item in result.suggestions))
        with self.assertRaises(PermissionError):
            analyse(
                source,
                frames,
                replace(access, model_allowed=lambda *_: False),
                vision=FixtureVision(),
            )
        with self.assertRaises(ContractError):
            VisionDraft("artist_credit", "claim")


@unittest.skipUnless(
    os.environ.get("VJSTV_TEST_MEDIA_RUNTIME") == "1", "opt-in isolated FFmpeg extraction"
)
class NativeAnalysisTests(unittest.TestCase):
    def test_isolated_transforms_feed_audio_and_visual_observations(self):
        with TemporaryDirectory() as folder:
            toolchain, path = native_fixture(Path(folder))
            processor = Processor(Worker(toolchain))
            with path.open("rb") as stream:
                expected = inspect_bytes(stream, 1_000_000, lambda: None)
                source, access = source_and_access(1000, expected.sha256, asset=expected.sha256)
                # Synthetic fixture operator admits this exact source and its local analysis samples.
                access = replace(
                    access,
                    binding_allowed=lambda candidate, digest: candidate == source
                    and len(digest) == 64,
                )
                frames, audio = extract(
                    processor,
                    stream,
                    source,
                    expected,
                    Container.ISO_BMFF,
                    access,
                    scratch_directory=folder,
                )
            self.assertEqual([frame.at_ms for frame in frames], [0, 200, 400, 600, 800])
            self.assertEqual(analyse(source, frames, access).shots[-1].span.end_ms, 1000)
            report = audio_analyse(source, audio, access)
            self.assertEqual([event.label for event in report.events], ["silence"])
            self.assertFalse(report.cues)
