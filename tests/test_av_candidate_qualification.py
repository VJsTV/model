from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evals.av_analysis.qualification import ReferenceCue, Suite, _align_intervals, run_comparison
from evals.av_analysis.qualification_fixture import demo, fixture_suite, local_fixture
from vjstv.contracts import ContractError


class CandidateQualificationTests(unittest.TestCase):
    def test_synthetic_local_comparison_surfaces_errors_and_unavailable_candidates(self):
        report = demo()
        rows = {item["id"]: item for item in report["candidates"]}
        self.assertTrue(report["synthetic"])
        speech, vision = rows["fixture-speech"], rows["fixture-vision"]
        self.assertEqual(speech["state"], "synthetic_measurement")
        self.assertEqual(speech["resources"]["completed"], 2)
        self.assertEqual(speech["quality"]["overall"]["gated_without_request"], 2)
        errors = speech["quality"]["overall"]["language_error_rates"]
        self.assertEqual(errors["es"]["error_rate"], 0)
        self.assertGreater(errors["ja"]["error_rate"], 0)
        self.assertEqual(speech["quality"]["overall"]["window_cues"], 2)
        self.assertEqual(speech["quality"]["overall"]["backend_cues"], 0)
        self.assertEqual(vision["quality"]["overall"]["false_visible_text_cases"], 1)
        self.assertEqual(vision["quality"]["overall"]["tag_matches"], 1)
        alternate_speech = rows["fixture-speech-alt"]
        alternate_vision = rows["fixture-vision-alt"]
        self.assertEqual(
            [row["id"] for row in speech["cases"]], [row["id"] for row in alternate_speech["cases"]]
        )
        self.assertEqual(
            [row["id"] for row in vision["cases"]], [row["id"] for row in alternate_vision["cases"]]
        )
        self.assertEqual(
            alternate_speech["quality"]["overall"]["language_error_rates"]["ja"]["error_rate"], 0
        )
        self.assertEqual(alternate_vision["quality"]["overall"]["false_visible_text_cases"], 0)
        for candidate in (
            "whisper-turbo",
            "parakeet-v3",
            "qwen3-vl-8b",
            "qwen3-vl-2b",
            "clap-htsat",
        ):
            self.assertEqual(rows[candidate]["state"], "unqualified")
            self.assertNotIn("quality", rows[candidate])
        serialized = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("Hola luz", serialized)
        self.assertNotIn("光です", serialized)
        self.assertNotIn("LOX", serialized)
        self.assertNotIn(".sock", serialized)

    def test_digest_changes_when_reference_changes(self):
        suite, _ = fixture_suite()
        first = suite.cases[0]
        changed = replace(
            first.sample, captions=(replace(first.sample.captions[0], text="Cambio"),)
        )
        new_suite = replace(suite, cases=(replace(first, sample=changed), *suite.cases[1:]))
        self.assertNotEqual(suite.digest, new_suite.digest)
        self.assertEqual(changed.digest, first.sample.digest)
        with self.assertRaises(ContractError):
            replace(
                first, sample=replace(first.sample, captions=(ReferenceCue(0, 1001, "es", "Hola"),))
            )
        with self.assertRaises(ContractError):
            Suite((first, first), suite.approval, True)

    def test_ordered_temporal_matching_is_one_to_one(self):
        expected = [(100, 400, "es"), (450, 700, "es"), (900, 1100, "ja")]
        actual = [(110, 415, "es"), (480, 650, "es"), (905, 1105, "fr"), (1400, 1500, "ja")]
        self.assertEqual(_align_intervals(expected, actual), (2, 40, 65))

    def test_admission_denial_prevents_any_local_request(self):
        with TemporaryDirectory() as directory, local_fixture(Path(directory).resolve()) as fixture:
            suite, access, candidates = fixture
            with patch.object(
                candidates[0].router, "infer", side_effect=AssertionError("unexpected dispatch")
            ):
                with self.assertRaises(PermissionError):
                    run_comparison(suite, candidates, access, suite_allowed=lambda *_: False)
                denied = replace(
                    access,
                    binding_allowed=lambda source, digest: source != suite.cases[-1].source
                    and access.binding_allowed(source, digest),
                )
                with self.assertRaises(PermissionError):
                    run_comparison(suite, candidates, denied, suite_allowed=lambda *_: True)
                with self.assertRaises(InterruptedError):
                    run_comparison(
                        suite,
                        candidates,
                        access,
                        suite_allowed=lambda *_: True,
                        cancelled=lambda: True,
                    )

    def test_fixture_runtime_cannot_measure_a_field_suite(self):
        with TemporaryDirectory() as directory, local_fixture(Path(directory).resolve()) as fixture:
            suite, access, candidates = fixture
            report = run_comparison(
                replace(suite, synthetic=False), candidates, access, suite_allowed=lambda *_: True
            )
            self.assertEqual(
                report["candidates"][0]["reason"], "fixture_runtime_requires_synthetic_cases"
            )
            self.assertEqual(
                report["candidates"][1]["reason"], "fixture_runtime_requires_synthetic_cases"
            )

    def test_model_withdrawal_discards_its_partial_measurement(self):
        with TemporaryDirectory() as directory, local_fixture(Path(directory).resolve()) as fixture:
            suite, access, candidates = fixture
            router = candidates[0].router
            infer = router.infer
            approved = True

            def revoke_after_response(*args, **kwargs):
                nonlocal approved
                response = infer(*args, **kwargs)
                approved = False
                return response

            access = replace(
                access, model_allowed=lambda pin, _: approved or pin.candidate == "fixture-vision"
            )
            with patch.object(router, "infer", side_effect=revoke_after_response):
                report = run_comparison(suite, candidates, access, suite_allowed=lambda *_: True)
            speech, vision = report["candidates"][:2]
            self.assertEqual(speech["reason"], "model_admission_unavailable")
            self.assertNotIn("cases", speech)
            self.assertEqual(vision["state"], "synthetic_measurement")
