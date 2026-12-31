"""Sampled visual observations and reviewable chapter proposals."""

from __future__ import annotations

from base64 import b64encode
from dataclasses import asdict, dataclass
from hashlib import sha256
from struct import pack
from typing import Protocol
from zlib import compress, crc32

from ..audio import caption_text
from ..contracts import ContractError
from ..inference.client import Router
from ..media import Segment
from ..media_assets import canonical_digest
from ..media_catalog import _wire
from ..rights import RightsAction
from ..timed_media import Access, ModelPin, Source, public_source


@dataclass(frozen=True, slots=True)
class Frame:
    at_ms: int
    width: int
    height: int
    rgb: bytes

    def __post_init__(self):
        if (
            type(self.at_ms) is not int
            or self.at_ms < 0
            or type(self.width) is not int
            or type(self.height) is not int
            or not 1 <= self.width <= 128
            or not 1 <= self.height <= 128
            or self.width * self.height > 4096
            or type(self.rgb) is not bytes
            or len(self.rgb) != 3 * self.width * self.height
        ):
            raise ContractError("invalid bounded RGB frame")

    @property
    def digest(self):
        return sha256(pack(">HH", self.width, self.height) + self.rgb).hexdigest()


def batch_digest(frames):
    return canonical_digest(tuple((frame.at_ms, frame.digest) for frame in frames))


@dataclass(frozen=True, slots=True)
class FrameMeasure:
    span: Segment
    frame_sha256: str
    rgb_mean: tuple[int, int, int]
    brightness: float
    pixel_change: float | None
    palette_change: float | None
    flash: bool


@dataclass(frozen=True, slots=True)
class Shot:
    span: Segment
    keyframe: FrameMeasure | None
    start_reason: str


@dataclass(frozen=True, slots=True)
class Chapter:
    span: Segment
    label: str
    supporting_shots: tuple[str, ...]
    status: str = "suggested"


_SHAPES = {"unknown", "circles", "rectangles", "lines", "mixed"}
_LAYOUTS = {"unknown", "centered", "repeated", "scattered"}


@dataclass(frozen=True, slots=True)
class VisionDraft:
    tag: str
    visible_text: str | None = None
    shape: str | None = None
    layout: str | None = None

    def __post_init__(self):
        if (self.shape is not None and self.shape not in _SHAPES
                or self.layout is not None and self.layout not in _LAYOUTS):
            raise ContractError("visual description requires observable shape and layout vocabulary")
        if self.tag not in (
            "geometric_shapes",
            "visible_text",
            "figure_like_shapes",
            "unclassified",
        ):
            raise ContractError("vision draft requires a controlled observable tag")
        if self.visible_text is not None:
            if self.tag != "visible_text":
                raise ContractError("OCR requires a visible-text tag")
            object.__setattr__(self, "visible_text", caption_text(self.visible_text))

    @property
    def description(self):
        if self.shape in _SHAPES - {"unknown"} and self.layout in _LAYOUTS - {"unknown"}:
            return f"{self.layout.capitalize()} {self.shape}."
        return None


@dataclass(frozen=True, slots=True)
class VisionSuggestion:
    frame: FrameMeasure
    model: ModelPin
    draft: VisionDraft
    status: str = "suggested"


class VisionAdapter(Protocol):
    pin: ModelPin

    def describe(self, frame: Frame, source: Source, cancelled) -> VisionDraft | None: ...


def _png(frame):
    def chunk(name, body):
        return pack(">I", len(body)) + name + body + pack(">I", crc32(name + body))

    stride = frame.width * 3
    rows = b"".join(
        b"\0" + frame.rgb[start : start + stride] for start in range(0, len(frame.rgb), stride)
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", pack(">IIBBBBB", frame.width, frame.height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", compress(rows))
        + chunk(b"IEND", b"")
    )


class BrokerVision:
    def __init__(self, router: Router, pin: ModelPin, *, descriptions=False):
        if not isinstance(router, Router) or type(descriptions) is not bool:
            raise ContractError("vision adapter requires the local broker")
        self.router, self.pin = router, pin
        self.descriptions = descriptions

    def describe(self, frame, source, cancelled):
        if not public_source(source):
            return None
        trace = canonical_digest((frame.digest, source.asset_sha256, frame.at_ms))
        prompt = (
            "Describe visible shapes or text only. Set tag to geometric_shapes, visible_text, "
            "figure_like_shapes, or unclassified. Give literal visible_text or use the word none."
        )
        output_schema = {"tag": "string", "visible_text": "string"}
        if self.descriptions:
            prompt += (" Use shape: circles, rectangles, lines, mixed or unknown. "
                       "Use layout: centered, repeated, scattered or unknown.")
            output_schema.update(shape="string", layout="string")
        result = self.router.infer(
            {
                "schema_version": "2",
                "op": "infer",
                "classification": "PUBLIC",
                "trace_id": trace,
                "model_digest": self.pin.broker_digest,
                "purpose": source.rights.scope.purpose,
                "capability": "vision",
                "prompt": prompt,
                "output_tokens": 128,
                "timeout_ms": 10000,
                "functions": {},
                "output_schema": output_schema,
                "media": {"mime": "image/png", "data": b64encode(_png(frame)).decode("ascii")},
            },
            cancelled=cancelled,
        )
        if result.get("status") != "completed":
            return None
        data = result["output"]["output"]
        text = data["visible_text"] if data["tag"] == "visible_text" else None
        if self.descriptions:
            return VisionDraft(data["tag"], text, data["shape"], data["layout"])
        return VisionDraft(data["tag"], text)


@dataclass(frozen=True, slots=True)
class SceneReport:
    source: Source
    frames_sha256: str
    method: str
    frame_measures: tuple[FrameMeasure, ...]
    shots: tuple[Shot, ...]
    chapters: tuple[Chapter, ...]
    suggestions: tuple[VisionSuggestion, ...]
    sampling_gaps: tuple[Segment, ...]
    max_sample_gap_ms: int

    def to_wire(self):
        return {"schema_version": "1", **_wire(asdict(self)), "source": self.source.wire()}


def _features(frame):
    sums = [0, 0, 0]
    histogram = [0] * 64
    pixels = frame.width * frame.height
    for red, green, blue in zip(frame.rgb[::3], frame.rgb[1::3], frame.rgb[2::3]):
        sums[0] += red
        sums[1] += green
        sums[2] += blue
        histogram[(red // 64) * 16 + (green // 64) * 4 + blue // 64] += 1
    rgb = tuple(round(value / pixels) for value in sums)
    brightness = (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255
    return rgb, brightness, tuple(value / pixels for value in histogram)


def _distance(previous, current):
    return sum(abs(a - b) for a, b in zip(previous.rgb, current.rgb)) / (255 * len(previous.rgb))


def _chapters(source, shots):
    groups = []
    current = []
    for shot in shots:
        if (
            current
            and shot.span.start_ms - current[0].span.start_ms >= 1200
            and shot.start_reason == "sampled_cut"
        ):
            groups.append(current)
            current = []
        current.append(shot)
    if current:
        if groups and current[-1].span.end_ms - current[0].span.start_ms < 400:
            groups[-1].extend(current)
        else:
            groups.append(current)
    return tuple(
        Chapter(
            source.span(
                group[0].span.start_ms - source.segment.start_ms,
                group[-1].span.end_ms - source.segment.start_ms,
            ),
            f"Visual interval {index}",
            tuple(shot.span.segment_id for shot in group),
        )
        for index, group in enumerate(groups, 1)
    )


def analyse(
    source: Source,
    frames: tuple[Frame, ...],
    access: Access,
    *,
    method="adaptive",
    keyframe_budget=12,
    max_step_ms=500,
    vision: VisionAdapter | None = None,
    cancelled=lambda: False,
):
    if (
        not isinstance(frames, tuple)
        or not 1 <= len(frames) <= 3000
        or not all(isinstance(frame, Frame) for frame in frames)
        or sum(len(frame.rgb) for frame in frames) > 8 * 1024**2
        or len({(frame.width, frame.height) for frame in frames}) != 1
        or method not in ("histogram", "adaptive")
        or type(keyframe_budget) is not int
        or not 1 <= keyframe_budget <= 32
        or type(max_step_ms) is not int
        or not 20 <= max_step_ms <= 2000
    ):
        raise ContractError("invalid scene sampling budget")
    times = tuple(frame.at_ms for frame in frames)
    if (
        times[0] != 0
        or any(a >= b for a, b in zip(times, times[1:]))
        or times[-1] >= source.duration_ms
    ):
        raise ContractError("samples must have an ordered source-relative clock")
    digest = batch_digest(frames)

    def check(*actions):
        if cancelled():
            raise InterruptedError("scene analysis cancelled")
        access.require(source, digest, *actions)

    measures, cuts, gaps = [], [(0, "source_start")], []
    bounds = (*times, source.duration_ms)
    previous = None
    flash_ends = set()
    for i, frame in enumerate(frames):
        if i % 16 == 0:
            check()
        rgb, brightness, histogram = _features(frame)
        step = bounds[i + 1] - frame.at_ms
        if step > max_step_ms:
            gaps.append(source.span(frame.at_ms + max_step_ms, bounds[i + 1]))
        linked = i > 0 and frame.at_ms - times[i - 1] <= max_step_ms
        palette = sum(abs(a - b) for a, b in zip(previous, histogram)) / 2 if linked else None
        motion = _distance(frames[i - 1], frame) if linked else None
        flash = False
        if (
            method == "adaptive"
            and linked
            and i + 1 < len(frames)
            and times[i + 1] - times[i - 1] <= 400
        ):
            prior = measures[-1]
            flash = (
                max(rgb) - min(rgb) <= 24
                and abs(brightness - prior.brightness) >= 0.32
                and _distance(frames[i - 1], frames[i + 1]) <= 0.11
            )
            if flash:
                flash_ends.add(i + 1)
        if i and not linked:
            cuts.append((i, "sampling_gap"))
        elif (
            linked
            and not flash
            and i not in flash_ends
            and (
                (method == "histogram" and palette >= 0.50)
                or (method == "adaptive" and motion >= 0.27 and (palette >= 0.35 or motion >= 0.58))
            )
        ):
            cuts.append((i, "sampled_cut"))
        measures.append(
            FrameMeasure(
                source.span(frame.at_ms, min(bounds[i + 1], frame.at_ms + max_step_ms)),
                frame.digest,
                rgb,
                round(brightness, 5),
                round(motion, 5) if linked else None,
                round(palette, 5) if linked else None,
                flash,
            )
        )
        previous = histogram

    picks = {
        index * len(cuts) // min(keyframe_budget, len(cuts))
        for index in range(min(keyframe_budget, len(cuts)))
    }
    shot_ranges = [*cuts, (len(frames), "end")]
    shots, suggestions = [], []
    for index, ((start, reason), (end, _)) in enumerate(zip(shot_ranges, shot_ranges[1:])):
        keyframe = None
        if index in picks:
            midpoint = (bounds[start] + bounds[end]) / 2
            candidates = [i for i in range(start, end) if not measures[i].flash]
            if candidates:
                selected = min(
                    candidates,
                    key=lambda i: (abs(times[i] - midpoint), measures[i].pixel_change or 0, i),
                )
                keyframe = measures[selected]
                if vision is not None:
                    check(RightsAction.EDIT)
                    access.require_model(vision.pin, source)
                    try:
                        draft = vision.describe(frames[selected], source, cancelled)
                    except (ContractError, OSError, TimeoutError):
                        draft = None
                    if isinstance(draft, VisionDraft):
                        suggestions.append(VisionSuggestion(keyframe, vision.pin, draft))
        shots.append(Shot(source.span(bounds[start], bounds[end]), keyframe, reason))
    check(RightsAction.EDIT) if vision is not None else check()
    if vision is not None:
        access.require_model(vision.pin, source)
    return SceneReport(
        source,
        digest,
        method,
        tuple(measures),
        tuple(shots),
        _chapters(source, shots),
        tuple(suggestions),
        tuple(gaps),
        max(b - a for a, b in zip(bounds, bounds[1:])),
    )
