"""Normalize bounded FFprobe observations without copying source tags."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
from fractions import Fraction
import json
import re

from ..contracts import ContractError, EvidenceRef, opaque_id
from ..media import MediaFormat
from ..media_assets import Integrity
from ..release_policy import require_digest

MAX_PROBE_BYTES = 256 * 1024
_UNKNOWN = (None, "N/A", "unknown", "unspecified")
_CONTAINER = {
    "matroska,webm": "matroska",
    "mov,mp4,m4a,3gp,3g2,mj2": "iso_bmff",
    "png_pipe": "png",
    "image2": "png",
}


@dataclass(frozen=True, slots=True)
class Stream:
    index: int
    kind: str
    codec: str | None
    duration_ms: int | None
    start_ms: int | None
    time_base: tuple[int, int] | None
    width: int | None
    height: int | None
    coded_width: int | None
    coded_height: int | None
    display_width: int | None
    display_height: int | None
    rotation: int | None
    pixel_aspect: tuple[int, int] | None
    average_rate: tuple[int, int] | None
    nominal_rate: tuple[int, int] | None
    rates_disagree: bool
    pixel_format: str | None
    color_primaries: str | None
    color_transfer: str | None
    color_matrix: str | None
    color_range: str | None
    channels: int | None
    layout: str | None
    sample_rate_hz: int | None
    attached_picture: bool


@dataclass(frozen=True, slots=True)
class Observation:
    asset: Integrity
    tool_sha256: str
    tool_version: str
    container: str
    duration_ms: int | None
    streams: tuple[Stream, ...]

    def to_wire(self) -> dict:
        return {"schema_version": "1", **asdict(self)}

    @property
    def video(self):
        return tuple(
            stream
            for stream in self.streams
            if stream.kind == "video" and not stream.attached_picture
        )

    @property
    def audio(self):
        return tuple(stream for stream in self.streams if stream.kind == "audio")


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ContractError("duplicate probe field")
    return result


def _integer(value, high, *, minimum=1):
    if value in _UNKNOWN:
        return None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,14}", value):
        value = int(value)
    if type(value) is not int or not minimum <= value <= high:
        raise ContractError("invalid probe integer")
    return value


def _milliseconds(value, *, signed=False):
    if value in _UNKNOWN:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"-?[0-9]{1,10}(?:\.[0-9]{1,12})?", value):
        raise ContractError("invalid probe timestamp")
    parsed = Decimal(value)
    if not signed and parsed < 0:
        raise ContractError("negative probe duration")
    return int(round(parsed * 1000))


def _ratio(value, separator):
    if value in _UNKNOWN or value in {f"0{separator}0", f"0{separator}1"}:
        return None
    if not isinstance(value, str) or not re.fullmatch(
        rf"[0-9]{{1,10}}{separator}[0-9]{{1,10}}", value
    ):
        raise ContractError("invalid probe ratio")
    numerator, denominator = map(int, value.split(separator))
    if not numerator or not denominator or max(numerator, denominator) > 2**31 - 1:
        raise ContractError("invalid probe ratio")
    ratio = Fraction(numerator, denominator)
    return ratio.numerator, ratio.denominator


def _label(value):
    if value in _UNKNOWN:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.() -]{0,62}", value):
        raise ContractError("invalid probe label")
    return value


def _rotation(raw):
    side_data = raw.get("side_data_list", [])
    if (
        not isinstance(side_data, list)
        or len(side_data) > 32
        or any(not isinstance(item, dict) for item in side_data)
    ):
        raise ContractError("invalid probe side data")
    values = {item["rotation"] % 360 for item in side_data if type(item.get("rotation")) is int}
    present = sum("rotation" in item for item in side_data)
    if present and (len(values) != 1 or present != 1):
        raise ContractError("invalid or conflicting rotation")
    return next(iter(values), None)


def _stream(raw):
    if not isinstance(raw, dict):
        raise ContractError("invalid probe stream")
    index = _integer(raw.get("index"), 65535, minimum=0)
    kind = raw.get("codec_type")
    if index is None or kind not in ("video", "audio", "subtitle", "data", "attachment", "unknown"):
        raise ContractError("invalid probe stream type or index")
    video = kind == "video"
    width = _integer(raw.get("width"), 65536) if video else None
    height = _integer(raw.get("height"), 65536) if video else None
    if (width is None) != (height is None):
        raise ContractError("incomplete probe resolution")
    rotation = _rotation(raw) if video else None
    swap = rotation in (90, 270)
    display_width, display_height = (height, width) if swap else (width, height)
    if rotation not in (0, 90, 180, 270, None):
        display_width, display_height = None, None
    average = _ratio(raw.get("avg_frame_rate"), "/") if video else None
    nominal = _ratio(raw.get("r_frame_rate"), "/") if video else None
    disposition = raw.get("disposition", {})
    if not isinstance(disposition, dict) or type(disposition.get("attached_pic", 0)) is not int:
        raise ContractError("invalid probe disposition")
    attached = disposition.get("attached_pic", 0)
    if attached not in (0, 1):
        raise ContractError("invalid attached picture marker")
    color_range = {"tv": "limited", "pc": "full", "mpeg": "limited", "jpeg": "full"}.get(
        _label(raw.get("color_range"))
    )
    return Stream(
        index=index,
        kind=kind,
        codec=_label(raw.get("codec_name")),
        duration_ms=_milliseconds(raw.get("duration")),
        start_ms=_milliseconds(raw.get("start_time"), signed=True),
        time_base=_ratio(raw.get("time_base"), "/"),
        width=width,
        height=height,
        coded_width=_integer(raw.get("coded_width"), 65536) if video else None,
        coded_height=_integer(raw.get("coded_height"), 65536) if video else None,
        display_width=display_width,
        display_height=display_height,
        rotation=rotation,
        pixel_aspect=_ratio(raw.get("sample_aspect_ratio"), ":") if video else None,
        average_rate=average,
        nominal_rate=nominal,
        rates_disagree=bool(average and nominal and average != nominal),
        pixel_format=_label(raw.get("pix_fmt")) if video else None,
        color_primaries=_label(raw.get("color_primaries")) if video else None,
        color_transfer=_label(raw.get("color_transfer")) if video else None,
        color_matrix=_label(raw.get("color_space")) if video else None,
        color_range=color_range,
        channels=_integer(raw.get("channels"), 128) if kind == "audio" else None,
        layout=_label(raw.get("channel_layout")) if kind == "audio" else None,
        sample_rate_hz=_integer(raw.get("sample_rate"), 768000) if kind == "audio" else None,
        attached_picture=bool(attached),
    )


def normalize(raw: bytes, asset: Integrity, *, tool_sha256: str, tool_version: str) -> Observation:
    """Parse only named FFprobe fields and anchor the observation to the exact measured object."""
    require_digest(tool_sha256)
    opaque_id(tool_version, "probe release")
    if (
        type(raw) is not bytes
        or not 1 <= len(raw) <= MAX_PROBE_BYTES
        or not isinstance(asset, Integrity)
    ):
        raise ContractError("invalid probe response size or identity")
    try:
        body = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(body, dict) or not isinstance(body.get("format"), dict):
            raise ContractError("missing probe container")
        streams = body.get("streams")
        if not isinstance(streams, list) or not 1 <= len(streams) <= 32:
            raise ContractError("invalid probe stream count")
        fields = body["format"]
        container = _CONTAINER.get(fields.get("format_name"))
        if container is None:
            raise ContractError("unsupported probe container")
        size = _integer(fields.get("size"), 2**53 - 1)
        if size is not None and size != asset.bytes:
            raise ContractError("probe size conflicts with verified object")
        observations = tuple(sorted(map(_stream, streams), key=lambda row: row.index))
        if len({row.index for row in observations}) != len(observations):
            raise ContractError("duplicate probe stream index")
        duration = _milliseconds(fields.get("duration"))
    except (ValueError, TypeError, RecursionError, UnicodeError) as error:
        if isinstance(error, ContractError):
            raise
        raise ContractError("malformed probe report") from None
    return Observation(asset, tool_sha256, tool_version, container, duration, observations)


@dataclass(frozen=True, slots=True)
class Conflict:
    field: str
    declared: object
    measured: object
    reason: str


@dataclass(frozen=True, slots=True)
class Reconciliation:
    declaration: EvidenceRef
    measurement: Observation
    conflicts: tuple[Conflict, ...]


def reconcile(
    declaration: MediaFormat,
    evidence: EvidenceRef,
    observation: Observation,
    *,
    duration_slack_ms=80,
):
    """Compare separately sourced claims. Unknown measurements stay visible as review reasons."""
    if (
        not isinstance(declaration, MediaFormat)
        or not isinstance(evidence, EvidenceRef)
        or not evidence.reviewed
    ):
        raise ContractError("reviewed declaration required")
    if (
        not isinstance(observation, Observation)
        or type(duration_slack_ms) is not int
        or not 0 <= duration_slack_ms <= 250
    ):
        raise ContractError("invalid probe reconciliation")
    differences = []

    def compare(field, supplied, actual, *, compatible=None):
        if supplied is not None and (
            actual is None
            or not (supplied == actual if compatible is None else compatible(supplied, actual))
        ):
            differences.append(
                Conflict(field, supplied, actual, "unmeasured" if actual is None else "conflict")
            )

    declared_container = {
        "mp4": "iso_bmff",
        "mov": "iso_bmff",
        "webm": "matroska",
        "mkv": "matroska",
    }.get(declaration.container, declaration.container)
    compare("container", declared_container, observation.container)
    compare(
        "duration_ms",
        declaration.duration_ms,
        observation.duration_ms,
        compatible=lambda supplied, actual: abs(supplied - actual) <= duration_slack_ms,
    )
    if declaration.video:
        video = observation.video[0] if observation.video else None
        for field in (
            "codec",
            "width",
            "height",
            "pixel_format",
            "color_range",
            "color_primaries",
            "color_transfer",
            "color_matrix",
        ):
            compare(
                f"video.{field}", getattr(declaration.video, field), getattr(video, field, None)
            )
        fps = (
            (declaration.video.fps_num, declaration.video.fps_den)
            if declaration.video.fps is not None
            else None
        )
        if fps:
            rate = Fraction(*fps)
            compare(
                "video.frame_rate",
                (rate.numerator, rate.denominator),
                video.average_rate if video else None,
            )
        if declaration.video.frame_rate_mode == "constant" and video and video.rates_disagree:
            differences.append(
                Conflict("video.frame_rate_mode", "constant", "rates_disagree", "conflict")
            )
        sar = declaration.video.pixel_aspect_num, declaration.video.pixel_aspect_den
        if sar[0] is not None:
            rate = Fraction(*sar)
            compare(
                "video.pixel_aspect",
                (rate.numerator, rate.denominator),
                video.pixel_aspect if video else None,
            )
    if declaration.audio is not None:
        compare("audio.track_count", len(declaration.audio), len(observation.audio))
        for index, (declared, measured) in enumerate(zip(declaration.audio, observation.audio)):
            for field in ("codec", "channels", "layout", "sample_rate_hz"):
                compare(
                    f"audio.{index}.{field}", getattr(declared, field), getattr(measured, field)
                )
    return Reconciliation(evidence, observation, tuple(differences))
