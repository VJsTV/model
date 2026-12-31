"""Fixed-rate analysis samples from admitted local media via the isolated worker."""

from __future__ import annotations

from fractions import Fraction
from tempfile import TemporaryFile

from ..audio import PCM
from ..contracts import ContractError
from ..media_assets import Integrity
from ..processing import Container, Processor, _admitted_streams, _input_options, inspect_bytes
from ..processing.worker import ProcessingError
from ..rights import RightsAction
from ..timed_media import Access, Source
from . import Frame, batch_digest

_STEP_MS = 200
_MAX_SAMPLE_EDGE = 32


def extract(
    processor: Processor,
    stream,
    source: Source,
    expected: Integrity,
    container: Container,
    access: Access,
    *,
    media_origin_ms=0,
    scratch_directory,
    cancelled=lambda: False,
):
    """Return small RGB samples and mono audio bound to a verified asset and explicit origin.

    RGB times are the resampling grid on the extraction clock. An absent audio stream
    produces None. Callers must admit each derived digest for analysis after extraction.
    """
    if (
        expected.sha256 != source.asset_sha256
        or container not in (Container.ISO_BMFF, Container.MATROSKA)
        or type(media_origin_ms) is not int
        or not 0 <= media_origin_ms <= source.segment.start_ms
        or source.duration_ms > min(120_000, processor.worker.limits.duration_ms)
    ):
        raise ContractError("invalid admitted extraction window")
    limits = processor.worker.limits
    begin = source.segment.start_ms - media_origin_ms
    end = begin + source.duration_ms

    def stop():
        if cancelled():
            return "cancelled"
        try:
            access.require(source, expected.sha256, RightsAction.EDIT)
        except PermissionError:
            return "rights_changed"
        return None

    access.require(source, expected.sha256, RightsAction.EDIT)
    observed = processor.probe(stream, expected, container, stop)
    video_stream = _admitted_streams(observed, limits)
    if end > observed.duration_ms or any(
        item.start_ms != 0 for item in (video_stream, *observed.audio)
    ):
        raise ProcessingError("extraction_window_unavailable")
    scale = min(Fraction(1), Fraction(_MAX_SAMPLE_EDGE, max(video_stream.width, video_stream.height)))
    width, height = (max(2, round(value * scale)) for value in (video_stream.width, video_stream.height))
    frame_bytes = width * height * 3
    start_seconds, end_seconds = begin / 1000, end / 1000
    inargs = (
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-cpucount",
        "1",
        "-filter_threads",
        "1",
        "-max_alloc",
        "67108864",
        *_input_options(container, limits),
    )
    tools = processor.worker.tools
    count = (source.duration_ms + _STEP_MS - 1) // _STEP_MS
    vf = (
        f"trim=start={start_seconds:.3f}:end={end_seconds:.3f},setpts=PTS-STARTPTS,"
        f"fps=5:start_time=0,scale={width}:{height}:flags=area:in_color_matrix=bt709,format=rgb24"
    )
    with TemporaryFile(dir=scratch_directory) as video:
        processor.worker._run(
            tools.ffmpeg,
            (
                *inargs,
                "-map",
                "0:v:0",
                "-an",
                "-vf",
                vf,
                "-frames:v",
                str(count),
                "-c:v",
                "rawvideo",
                "-threads",
                "1",
                "-f",
                "rawvideo",
                "pipe:1",
            ),
            stream,
            video,
            stop,
        )
        measured = inspect_bytes(video, count * frame_bytes, stop)
        if measured.bytes % frame_bytes:
            raise ProcessingError("incomplete_rgb_extraction")
        raw = video.read(measured.bytes)
    frames = tuple(
        Frame(index * _STEP_MS, width, height, raw[pos : pos + frame_bytes])
        for index, pos in enumerate(range(0, len(raw), frame_bytes))
    )
    audio = None
    if observed.audio:
        af = (
            f"atrim=start={start_seconds:.3f}:end={end_seconds:.3f},"
            "asetpts=PTS-STARTPTS,aresample=16000"
        )
        expected_bytes = source.duration_ms * 32
        with TemporaryFile(dir=scratch_directory) as pcm:
            processor.worker._run(
                tools.ffmpeg,
                (
                    *inargs,
                    "-map",
                    "0:a:0",
                    "-vn",
                    "-af",
                    af,
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-c:a",
                    "pcm_s16le",
                    "-f",
                    "s16le",
                    "pipe:1",
                ),
                stream,
                pcm,
                stop,
            )
            measured = inspect_bytes(pcm, expected_bytes, stop)
            if measured.bytes != expected_bytes:
                raise ProcessingError("audio_clock_mismatch")
            audio = PCM(pcm.read(measured.bytes))
    access.require(source, expected.sha256, RightsAction.EDIT)
    if inspect_bytes(stream, expected.bytes, stop) != expected:
        raise ProcessingError("input_integrity_mismatch")
    access.require(source, batch_digest(frames))
    if audio is not None:
        access.require(source, audio.digest)
    return frames, audio
