from dataclasses import replace
from hashlib import file_digest
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
import unittest

from test_offline_media_probe import measure
from vjstv.processing import (
    Container,
    Processor,
    Recipe,
    adaptive_ladder,
    inspect_bytes,
    plan,
    verify,
)
from vjstv.processing.worker import Limits, Pin, ProcessingError, Toolchain, Worker


def pinned(path):
    resolved = Path(path).resolve()
    with resolved.open("rb") as source:
        return Pin(resolved, file_digest(source, "sha256").hexdigest())


class PlanningTests(unittest.TestCase):
    def observation(self):
        raw = measure()
        return replace(
            raw,
            streams=(
                replace(
                    raw.video[0],
                    average_rate=(25, 1),
                    nominal_rate=(25, 1),
                    rates_disagree=False,
                    rotation=None,
                    coded_height=1080,
                ),
                raw.audio[0],
            ),
        )

    def test_sdr_ladder_and_output_checks(self):
        source = self.observation()
        low, high = adaptive_ladder(source)
        self.assertEqual((low.width, low.height, high.width, high.height), (640, 360, 1280, 720))
        self.assertEqual(plan(source, Recipe.POSTER).container, Container.PNG)
        with self.assertRaisesRegex(ProcessingError, "output_stream_mismatch"):
            verify(source, low)
        derivative = replace(
            source,
            container="iso_bmff",
            streams=(
                replace(
                    source.video[0],
                    codec="h264",
                    width=low.width,
                    height=low.height,
                    color_matrix="bt2020nc",
                ),
                source.audio[0],
            ),
        )
        with self.assertRaisesRegex(ProcessingError, "output_color_or_rate_mismatch"):
            verify(derivative, low)

    def test_unsupported_codec_color_and_budget_hold(self):
        source = self.observation()
        for change, code in (
            ({"codec": "unapproved"}, "unsupported_codec"),
            ({"color_transfer": "smpte2084"}, "color_or_geometry_requires_review"),
            ({"rates_disagree": True}, "frame_rate_requires_review"),
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ProcessingError, code):
                plan(
                    replace(source, streams=(replace(source.video[0], **change), source.audio[0])),
                    Recipe.PROXY,
                )
        with self.assertRaisesRegex(ProcessingError, "duration_outside_profile"):
            plan(source, Recipe.PROXY, Limits(duration_ms=1000))


@unittest.skipUnless(
    os.environ.get("VJSTV_TEST_MEDIA_RUNTIME") == "1", "opt-in Linux FFmpeg integration"
)
class NativeWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name)
        ffmpeg = shutil.which("ffmpeg")
        ffprobe = shutil.which("ffprobe")
        cc = shutil.which("cc")
        if not (ffmpeg and ffprobe and cc):
            raise RuntimeError("native test needs FFmpeg, FFprobe, and cc")
        shim = cls.root / "guard.so"
        native = Path(__file__).parents[1] / "src/vjstv/processing/native_lockdown.c"
        subprocess.run(
            [
                cc,
                "-std=c11",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fPIC",
                "-shared",
                "-o",
                str(shim),
                str(native),
                "-ldl",
            ],
            check=True,
            timeout=30,
            capture_output=True,
        )
        cls.tools = Toolchain(
            pinned(ffmpeg), pinned(ffprobe), pinned(shim), "fixture-ffmpeg", "fixture-ffprobe"
        )
        cls.source = cls.root / "input.mp4"
        subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=128x72:rate=25",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=48000:cl=stereo",
                "-t",
                "1",
                "-threads",
                "1",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-vf",
                "setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709",
                "-c:a",
                "aac",
                str(cls.source),
            ],
            check=True,
            timeout=30,
            capture_output=True,
        )

    def test_reproducible_preview_and_poster_and_immutable_source(self):
        processor = Processor(Worker(self.tools))
        with self.source.open("rb") as source:
            expected = inspect_bytes(source, 1_000_000, lambda: None)
            observation = processor.probe(source, expected, Container.ISO_BMFF)
            manifests = []
            for recipe in (Recipe.PREVIEW, Recipe.PREVIEW, Recipe.POSTER):
                with TemporaryFile(dir=self.root) as output:
                    manifests.append(
                        processor.render(
                            source, output, observation, Container.ISO_BMFF, recipe
                        ).to_wire()
                    )
            self.assertEqual(manifests[0], manifests[1])
            self.assertEqual(manifests[2]["output"]["container"], "png")
            self.assertEqual(inspect_bytes(source, 1_000_000, lambda: None), expected)

    def test_output_quota_and_cancel_discard_incomplete_bytes(self):
        with self.source.open("rb") as source, TemporaryFile(dir=self.root) as output:
            processor = Processor(Worker(self.tools, Limits(output_bytes=512)))
            expected = inspect_bytes(source, 1_000_000, lambda: None)
            observation = processor.probe(source, expected, Container.ISO_BMFF)
            with self.assertRaises(ProcessingError):
                processor.render(source, output, observation, Container.ISO_BMFF, Recipe.PREVIEW)
            self.assertEqual(output.read(), b"")
            processor = Processor(Worker(self.tools))
            cancelled = False

            def cancel_at_verification():
                nonlocal cancelled
                cancelled = True

            with self.assertRaisesRegex(ProcessingError, "cancelled"):
                processor.render(
                    source,
                    output,
                    observation,
                    Container.ISO_BMFF,
                    Recipe.PREVIEW,
                    lambda: "cancelled" if cancelled else None,
                    on_verify=cancel_at_verification,
                )
            self.assertEqual(output.read(), b"")

    def test_guards_deny_file_open_network_and_kill_timed_out_fixture(self):
        text = self.root / "boundary.c"
        binary = self.root / "boundary"
        text.write_text(
            "#include <unistd.h>\n#include <fcntl.h>\n#include <sys/socket.h>\n#include <errno.h>\n"
            "int main(int argc, char **argv){\n"
            "if(argc>1){for(;;)sleep(3);}\n"
            'if(open("/dev/null",O_RDONLY)!=-1 || errno!=EPERM)return 1;\n'
            "if(socket(AF_INET,SOCK_STREAM,0)!=-1 || errno!=EPERM)return 2;\n"
            'return write(1,"confined",8)==8?0:3;}\n'
        )
        subprocess.run([shutil.which("cc"), "-o", str(binary), str(text)], check=True, timeout=30)
        worker = Worker(self.tools, Limits(wall_seconds=1, cpu_seconds=3))
        with self.source.open("rb") as source:
            self.assertEqual(
                worker._run(pinned(binary), ("boundary",), source, None, lambda: None), b"confined"
            )
            with self.assertRaisesRegex(ProcessingError, "worker_timeout"):
                worker._run(pinned(binary), ("boundary", "wait"), source, None, lambda: None)

    def test_failed_preload_receives_no_input_or_output_descriptor(self):
        invalid = self.root / "invalid-guard.so"
        invalid.write_text("synthetic invalid loader input")
        worker = Worker(replace(self.tools, lockdown=pinned(invalid)))
        with self.source.open("rb") as source, TemporaryFile(dir=self.root) as output:
            with self.assertRaisesRegex(ProcessingError, "isolation_unconfirmed"):
                worker._run(pinned(shutil.which("cat")), ("cat",), source, output, lambda: None)
            self.assertEqual(output.read(), b"")
