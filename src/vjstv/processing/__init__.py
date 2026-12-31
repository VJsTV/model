"""Finite local media recipes with independent post-render verification."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
from fractions import Fraction
from hashlib import sha256
import os
import stat
from typing import BinaryIO

from ..contracts import ContractError
from ..media_assets import Integrity, canonical_digest
from ..probe import Observation, normalize
from .worker import Limits, ProcessingError, Stop, Worker, check_stop


class Container(StrEnum):
    MATROSKA = "matroska"
    ISO_BMFF = "iso_bmff"
    PNG = "png"


class Recipe(StrEnum):
    PROXY = "sdr_proxy"
    PREVIEW = "sdr_preview"
    POSTER = "poster"
    ADAPTIVE_LOW = "adaptive_low"
    ADAPTIVE_HIGH = "adaptive_high"


_DEMUXER = {Container.MATROSKA: "matroska", Container.ISO_BMFF: "mov", Container.PNG: "png_pipe"}
_VIDEO_CODECS = {"ffv1", "h264", "hevc", "vp8", "vp9", "av1", "prores"}
_AUDIO_CODECS = {"aac", "opus", "flac", "pcm_s16le", "pcm_s24le", "pcm_f32le"}
_SDR_PIXELS = {"yuv420p", "yuv422p", "yuv444p", "yuv420p10le", "yuv422p10le"}
_BOUNDS = {
    Recipe.PROXY: (960, 540, 22),
    Recipe.PREVIEW: (640, 360, 24),
    Recipe.POSTER: (640, 360, 0),
    Recipe.ADAPTIVE_LOW: (640, 360, 27),
    Recipe.ADAPTIVE_HIGH: (1280, 720, 20),
}
_ENTRIES = (
    "format=format_name,duration,size:"
    "stream=index,codec_type,codec_name,duration,start_time,time_base,width,height,coded_width,coded_height,"
    "sample_aspect_ratio,avg_frame_rate,r_frame_rate,pix_fmt,color_primaries,color_transfer,color_space,"
    "color_range,channels,channel_layout,sample_rate:stream_side_data=rotation:stream_disposition=attached_pic"
)


@dataclass(frozen=True, slots=True)
class Plan:
    recipe: Recipe
    container: Container
    source: Integrity
    width: int
    height: int
    rate: tuple[int, int]
    duration_ms: int | None
    source_time_base: tuple[int, int]
    audio_channels: int | None
    source_range: str
    crf: int
    revision: str = "sdr-v1"

    @property
    def digest(self):
        return canonical_digest(asdict(self))


@dataclass(frozen=True, slots=True)
class Result:
    plan: Plan
    source: Observation
    output: Observation
    encoder_sha256: str
    encoder_release: str
    isolation_sha256: str

    def to_wire(self):
        return {
            "schema_version": "1",
            **asdict(self),
            "source": self.source.to_wire(),
            "output": self.output.to_wire(),
            "plan_digest": self.plan.digest,
        }


def _input_options(container: Container, limits: Limits):
    options = (
        "-protocol_whitelist",
        "fd",
        "-f",
        _DEMUXER[container],
        "-probesize",
        "4194304",
        "-analyzeduration",
        "3000000",
        "-threads",
        "1",
        "-max_pixels",
        str(limits.max_pixels),
    )
    if container is Container.ISO_BMFF:
        options += ("-enable_drefs", "0", "-use_absolute_path", "0")
    return (*options, "-i", "fd:")


def _magic(stream, container):
    stream.seek(0)
    header = stream.read(16)
    stream.seek(0)
    return {
        Container.MATROSKA: header.startswith(b"\x1a\x45\xdf\xa3"),
        Container.ISO_BMFF: header[4:8] == b"ftyp",
        Container.PNG: header.startswith(b"\x89PNG\r\n\x1a\n"),
    }[container]


def inspect_bytes(stream: BinaryIO, limit: int, stop: Stop) -> Integrity:
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        raise ProcessingError("invalid_job_descriptor")
    stream.flush()
    stream.seek(0)
    digest = sha256()
    count = 0
    while True:
        check_stop(stop)
        chunk = stream.read(min(limit - count + 1, 1024**2))
        if not chunk:
            break
        count += len(chunk)
        if count > limit:
            raise ProcessingError("byte_quota")
        digest.update(chunk)
    stream.seek(0)
    if not count:
        raise ProcessingError("empty_media")
    return Integrity(digest.hexdigest(), count)


def _admitted_streams(observation, limits):
    if observation.duration_ms is None or not 1 <= observation.duration_ms <= limits.duration_ms:
        raise ProcessingError("duration_outside_profile")
    if (
        len(observation.video) != 1
        or len(observation.audio) > 1
        or len(observation.streams) != 1 + len(observation.audio)
    ):
        raise ProcessingError("unsupported_stream_configuration")
    video = observation.video[0]
    if video.codec not in _VIDEO_CODECS or any(
        audio.codec not in _AUDIO_CODECS for audio in observation.audio
    ):
        raise ProcessingError("unsupported_codec")
    if (
        video.width is None
        or video.height is None
        or not 2 <= video.width
        or not 2 <= video.height
        or max(video.width, video.coded_width or 0) * max(video.height, video.coded_height or 0)
        > limits.max_pixels
    ):
        raise ProcessingError("resolution_outside_profile")
    if video.average_rate is None or video.time_base is None or video.rates_disagree:
        raise ProcessingError("frame_rate_requires_review")
    if not 12 <= Fraction(*video.average_rate) <= limits.peak_fps:
        raise ProcessingError("frame_rate_outside_profile")
    if (
        video.rotation not in (0, None)
        or video.pixel_aspect != (1, 1)
        or video.pixel_format not in _SDR_PIXELS
        or video.color_range not in ("limited", "full")
        or (video.color_primaries, video.color_transfer, video.color_matrix)
        != ("bt709", "bt709", "bt709")
    ):
        raise ProcessingError("color_or_geometry_requires_review")
    if observation.audio:
        audio = observation.audio[0]
        if (
            audio.channels not in (1, 2)
            or not audio.sample_rate_hz
            or audio.sample_rate_hz > 192000
        ):
            raise ProcessingError("audio_requires_review")
        if audio.layout not in (None, "mono" if audio.channels == 1 else "stereo"):
            raise ProcessingError("audio_requires_review")
    return video


def plan(source: Observation, recipe: Recipe, limits: Limits = Limits()) -> Plan:
    if not isinstance(recipe, Recipe):
        raise ContractError("unsupported media recipe")
    video = _admitted_streams(source, limits)
    max_width, max_height, crf = _BOUNDS[recipe]
    scale = min(Fraction(1), Fraction(max_width, video.width), Fraction(max_height, video.height))
    width, height = (max(2, int(value * scale) // 2 * 2) for value in (video.width, video.height))
    frame_rate = min(Fraction(*video.average_rate), Fraction(30))
    poster = recipe is Recipe.POSTER
    duration = min(source.duration_ms, 5000) if recipe is Recipe.PREVIEW else source.duration_ms
    return Plan(
        recipe,
        Container.PNG if poster else Container.ISO_BMFF,
        source.asset,
        width,
        height,
        (frame_rate.numerator, frame_rate.denominator),
        None if poster else duration,
        video.time_base,
        source.audio[0].channels if source.audio and not poster else None,
        video.color_range,
        crf,
    )


def adaptive_ladder(source: Observation, limits: Limits = Limits()) -> tuple[Plan, ...]:
    low = plan(source, Recipe.ADAPTIVE_LOW, limits)
    high = plan(source, Recipe.ADAPTIVE_HIGH, limits)
    return (low,) if (high.width, high.height) == (low.width, low.height) else (low, high)


def _transcode_options(container, target, limits):
    rate = "/".join(map(str, target.rate))
    input_range = "tv" if target.source_range == "limited" else "pc"
    scale = f"scale={target.width}:{target.height}:in_color_matrix=bt709:in_range={input_range}"
    args = (
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-cpucount",
        "1",
        "-filter_threads",
        "1",
        "-filter_complex_threads",
        "1",
        "-max_alloc",
        "67108864",
        *_input_options(container, limits),
        "-map",
        "0:v:0",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
    )
    if target.container is Container.PNG:
        return (
            *args,
            "-frames:v",
            "1",
            "-vf",
            scale + ":out_range=pc,format=rgb24",
            "-an",
            "-c:v",
            "png",
            "-threads",
            "1",
            "-f",
            "image2pipe",
            "pipe:1",
        )
    audio = (
        ("-an",)
        if target.audio_channels is None
        else (
            "-map",
            "0:a:0",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-ar",
            "48000",
            "-ac",
            str(target.audio_channels),
        )
    )
    return (
        *args,
        "-t",
        f"{target.duration_ms // 1000}.{target.duration_ms % 1000:03d}",
        "-vf",
        scale + f":out_range=tv,setsar=1,fps={rate},format=yuv420p",
        "-c:v",
        "libx264",
        "-threads",
        "1",
        "-preset",
        "veryfast",
        "-crf",
        str(target.crf),
        "-g",
        str(max(1, round(Fraction(*target.rate) * 2))),
        "-sc_threshold",
        "0",
        "-bf",
        "0",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-color_range",
        "tv",
        *audio,
        "-fflags",
        "+bitexact",
        "-flags:v",
        "+bitexact",
        "-f",
        "mp4",
        "fd:",
    )


def verify(observation: Observation, target: Plan):
    expected_codec = "png" if target.container is Container.PNG else "h264"
    if (
        observation.container != target.container
        or len(observation.video) != 1
        or len(observation.streams) != 1 + (target.audio_channels is not None)
    ):
        raise ProcessingError("output_stream_mismatch")
    video = observation.video[0]
    if (video.codec, video.width, video.height) != (expected_codec, target.width, target.height):
        raise ProcessingError("output_video_mismatch")
    if target.container is Container.PNG:
        if (video.pixel_format, video.color_primaries, video.color_transfer, video.color_range) != (
            "rgb24",
            "bt709",
            "bt709",
            "full",
        ):
            raise ProcessingError("output_color_mismatch")
        return
    if (
        video.average_rate != target.rate
        or video.rates_disagree
        or video.pixel_aspect != (1, 1)
        or video.pixel_format != "yuv420p"
        or (video.color_primaries, video.color_transfer, video.color_matrix, video.color_range)
        != ("bt709", "bt709", "bt709", "limited")
    ):
        raise ProcessingError("output_color_or_rate_mismatch")
    if observation.duration_ms is None or abs(observation.duration_ms - target.duration_ms) > 180:
        raise ProcessingError("output_duration_mismatch")
    if target.audio_channels is not None:
        if len(observation.audio) != 1:
            raise ProcessingError("output_audio_mismatch")
        audio = observation.audio[0]
        if (audio.codec, audio.channels, audio.sample_rate_hz) != (
            "aac",
            target.audio_channels,
            48000,
        ):
            raise ProcessingError("output_audio_mismatch")
        if (
            video.start_ms is None
            or audio.start_ms is None
            or video.duration_ms is None
            or audio.duration_ms is None
            or abs(video.start_ms - audio.start_ms) > 120
            or abs(video.duration_ms - audio.duration_ms) > 180
        ):
            raise ProcessingError("output_av_sync_mismatch")


class Processor:
    def __init__(self, worker: Worker):
        self.worker = worker

    def probe(self, source, expected, container, stop: Stop = lambda: None, *, derivative=False):
        if not isinstance(container, Container) or not isinstance(expected, Integrity):
            raise ContractError("expected format and integrity required")
        limits = self.worker.limits
        size_limit = limits.output_bytes if derivative else limits.input_bytes
        if expected.bytes > size_limit:
            raise ProcessingError("byte_quota")
        if inspect_bytes(source, size_limit, stop) != expected:
            raise ProcessingError("input_integrity_mismatch")
        if not _magic(source, container):
            raise ProcessingError("container_mismatch")
        tools = self.worker.tools
        args = (
            "ffprobe",
            "-v",
            "error",
            "-cpucount",
            "1",
            "-max_alloc",
            "67108864",
            *_input_options(container, limits),
            "-show_entries",
            _ENTRIES,
            "-of",
            "json",
        )
        raw = self.worker._run(tools.ffprobe, args, source, None, stop)
        try:
            observation = normalize(
                raw, expected, tool_sha256=tools.ffprobe.sha256, tool_version=tools.ffprobe_release
            )
        except ContractError:
            raise ProcessingError("invalid_probe_observation") from None
        if observation.container != container:
            raise ProcessingError("container_mismatch")
        return observation

    def render(
        self,
        source,
        output,
        observation,
        container: Container,
        recipe: Recipe,
        stop: Stop = lambda: None,
        *,
        on_verify=lambda: None,
    ):
        limits, tools = self.worker.limits, self.worker.tools
        if (
            not isinstance(container, Container)
            or observation.container != container
            or container is Container.PNG
        ):
            raise ProcessingError("container_mismatch")
        target = plan(observation, recipe, limits)
        if inspect_bytes(source, limits.input_bytes, stop) != observation.asset:
            raise ProcessingError("input_integrity_mismatch")
        if os.path.samestat(os.fstat(source.fileno()), os.fstat(output.fileno())):
            raise ProcessingError("output_aliases_source")
        output.seek(0)
        if output.read(1):
            raise ProcessingError("nonempty_output")
        output.seek(0)
        try:
            self.worker._run(
                tools.ffmpeg, _transcode_options(container, target, limits), source, output, stop
            )
            on_verify()
            measured = inspect_bytes(output, limits.output_bytes, stop)
            derivative = self.probe(output, measured, target.container, stop, derivative=True)
            verify(derivative, target)
            decode = (
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-cpucount",
                "1",
                "-max_alloc",
                "67108864",
                *_input_options(target.container, limits),
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-f",
                "null",
                "pipe:1",
            )
            self.worker._run(tools.ffmpeg, decode, output, None, stop)
            output.seek(0, os.SEEK_END)
            output.seek(0)
            return Result(
                target,
                observation,
                derivative,
                tools.ffmpeg.sha256,
                tools.ffmpeg_release,
                tools.lockdown.sha256,
            )
        except BaseException:
            output.seek(0)
            output.truncate()
            raise
