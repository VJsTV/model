from dataclasses import asdict
import json
from pathlib import Path
import unittest

from vjstv.contracts import ContractError, EvidenceRef, Visibility
from vjstv.media import AudioFormat, MediaFormat, VideoFormat
from vjstv.media_assets import Integrity
from vjstv.probe import normalize, reconcile

FIXTURE = Path(__file__).parent / "fixtures" / "offline-media" / "probe.v1.json"
OBJECT = Integrity("1" * 64, 123)


def measure(content=FIXTURE.read_bytes()):
    return normalize(content, OBJECT, tool_sha256="2" * 64, tool_version="fixture:probe-7.1")


class ProbeTests(unittest.TestCase):
    def test_exact_rates_rotation_audio_color_and_ignored_tags(self):
        report = measure()
        self.assertEqual(report, measure())
        self.assertEqual([item.index for item in report.streams], [0, 1, 2, 3])
        [video] = report.video
        self.assertEqual(video.average_rate, (30_000, 1001))
        self.assertEqual(video.time_base, (1, 1000))
        self.assertTrue(video.rates_disagree)
        self.assertEqual(
            (video.rotation, video.display_width, video.display_height), (270, 1080, 1920)
        )
        self.assertEqual(
            (video.coded_height, video.color_matrix, video.color_range), (1088, "bt709", "limited")
        )
        self.assertEqual([audio.channels for audio in report.audio], [2, 6])
        self.assertEqual(report.streams[-1].kind, "subtitle")
        self.assertNotIn("IGNORED_MARKER", json.dumps(report.to_wire()))

    def test_truncated_duplicate_invalid_denominator_and_wrong_size(self):
        bad = json.loads(FIXTURE.read_bytes())
        bad["streams"][1]["avg_frame_rate"] = "30000/0"
        with self.assertRaises(ContractError):
            measure(json.dumps(bad).encode())
        for content in (b"{", b'{"streams":[],"streams":[]}', b"x" * (256 * 1024 + 1)):
            with self.subTest(length=len(content)), self.assertRaises(ContractError):
                measure(content)
        bad = json.loads(FIXTURE.read_bytes())
        bad["format"]["size"] = "124"
        with self.assertRaises(ContractError):
            measure(json.dumps(bad).encode())

    def test_silence_unknowns_and_conflicts_preserve_declarations(self):
        fixture = json.loads(FIXTURE.read_bytes())
        fixture["streams"] = [fixture["streams"][1]]
        fixture["streams"][0]["color_space"] = "unknown"
        observation = measure(json.dumps(fixture).encode())
        self.assertEqual(observation.audio, ())
        declaration = MediaFormat(
            "mkv",
            1400,
            VideoFormat(width=1920, height=1080, fps_num=25, fps_den=1, color_matrix="bt709"),
            (AudioFormat(channels=2),),
        )
        original = asdict(declaration)
        evidence = EvidenceRef(
            "declaration", "fixture-1", "fixture:declaration", Visibility.PRIVATE, True
        )
        comparison = reconcile(declaration, evidence, observation)
        self.assertEqual(comparison.declaration, evidence)
        self.assertEqual(comparison.measurement, observation)
        self.assertEqual(asdict(declaration), original)
        self.assertEqual(
            {row.field: row.reason for row in comparison.conflicts},
            {
                "duration_ms": "conflict",
                "video.frame_rate": "conflict",
                "video.color_matrix": "unmeasured",
                "audio.track_count": "conflict",
            },
        )
