from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from evals.av_analysis.features import evaluate, make_frames
from evals.av_analysis.replay import PIN, source_and_access
from vjstv.contracts import ContractError
from vjstv.inference.client import Router
from vjstv.scenes import BrokerVision, analyse, batch_digest
from vjstv.scenes.features import measure


class VisualFeatureTests(TestCase):
    def test_judged_patterns_and_sparse_flow(self):
        report = evaluate()
        self.assertEqual(report["pattern_correct"], 7)
        self.assertEqual((report["flow_correct"], report["flow_cases"]), (2, 2))
        flash = next(row for row in report["cases"] if row["id"] == "bands-and-flash")
        self.assertFalse(flash["flow_pixels"])

    def test_time_provenance_histogram_and_live_revocation(self):
        frames = make_frames({"stimulus": "texture", "dx": 1, "dy": 0})
        source, access = source_and_access(600, batch_digest(frames), offset=1200)
        scene = analyse(source, frames, access)
        report = measure(source, frames, scene, access)
        self.assertEqual(sum(report.composition[0].rgb_bins), frames[0].width * frames[0].height)
        self.assertEqual((report.motion[0].span.start_ms, report.motion[0].span.end_ms), (1200, 1400))
        self.assertEqual(report.motion[0].previous_sha256, frames[0].digest)
        self.assertLessEqual(report.motion[0].accepted_blocks, report.motion[0].examined_blocks)
        with self.assertRaises(PermissionError):
            measure(source, frames, scene, replace(access, evidence_allowed=lambda _: False))
        with self.assertRaises(ContractError):
            measure(source, frames, replace(scene, frames_sha256="b" * 64), access)

    def test_local_description_uses_observable_vocabulary(self):
        frame = make_frames({"stimulus": "grid"})[0]
        source, _ = source_and_access(200, batch_digest((frame,)))
        router = Mock(spec=Router)
        router.infer.return_value = {"status": "completed", "output": {"output": {
            "tag": "geometric_shapes", "visible_text": "none", "shape": "rectangles", "layout": "repeated"}}}
        vision = BrokerVision(router, PIN, descriptions=True)
        self.assertEqual(vision.describe(frame, source, lambda: False).description, "Repeated rectangles.")
        draft = router.infer.return_value["output"]["output"]
        draft["shape"] = "features attributed to an artist"
        with self.assertRaises(ContractError):
            vision.describe(frame, source, lambda: False)
