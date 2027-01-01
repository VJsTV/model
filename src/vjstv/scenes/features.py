"""Measured sample composition, pattern and sparse optical flow."""

from dataclasses import asdict, dataclass
from statistics import median

from ..contracts import ContractError
from ..media import Segment
from ..media_catalog import _wire
from ..timed_media import Access, Source
from . import Frame, SceneReport, _features, batch_digest

_BLOCK = 4
_RADIUS = 2


@dataclass(frozen=True, slots=True)
class Composition:
    span: Segment
    frame_sha256: str
    rgb_bins: tuple[int, ...]
    edges_by_quadrant: tuple[float, ...]
    left_right_symmetry: float
    top_bottom_symmetry: float
    pattern: str


@dataclass(frozen=True, slots=True)
class Motion:
    span: Segment
    previous_sha256: str
    current_sha256: str
    dx_pixels: float
    dy_pixels: float
    accepted_blocks: int
    examined_blocks: int
    moving_fraction: float


@dataclass(frozen=True, slots=True)
class FeatureReport:
    source: Source
    frames_sha256: str
    sample_width: int
    sample_height: int
    composition: tuple[Composition, ...]
    motion: tuple[Motion, ...]

    def to_wire(self):
        return {"schema_version": "1", "method": "sampled-grid-v1",
                **_wire(asdict(self)), "source": self.source.wire()}


def _luma(frame):
    return tuple((54 * r + 183 * g + 19 * b) >> 8
                 for r, g, b in zip(frame.rgb[::3], frame.rgb[1::3], frame.rgb[2::3]))


def _repeats(pixels, width, height, *, horizontal):
    rows = (tuple(pixels[y * width:(y + 1) * width]) for y in range(height))
    lines = tuple(rows)
    if not horizontal:
        lines = tuple(zip(*lines, strict=True))
    length = len(lines[0])
    if sum(abs(a - b) for line in lines for a, b in zip(line, line[1:])) < 8 * len(lines) * (length - 1):
        return False
    return any(sum(abs(a - b) for line in lines for a, b in zip(line, line[lag:]))
               <= 6 * len(lines) * (length - lag) for lag in range(2, min(8, length // 2) + 1))


def _composition(frame, pixels, span):
    width, height = frame.width, frame.height
    quadrants, sample_counts = [0] * 4, [0] * 4
    dx_total = dy_total = 0
    for y in range(height):
        for x in range(width):
            i = y * width + x
            dx = abs(pixels[i] - pixels[i + 1]) if x + 1 < width else 0
            dy = abs(pixels[i] - pixels[i + width]) if y + 1 < height else 0
            dx_total += dx
            dy_total += dy
            zone = 2 * (y >= height // 2) + (x >= width // 2)
            sample_counts[zone] += 1
            quadrants[zone] += max(dx, dy) >= 32
    _, _, histogram = _features(frame)
    count = width * height
    lr = sum(abs(pixels[y * width + x] - pixels[y * width + width - x - 1])
             for y in range(height) for x in range(width))
    tb = sum(abs(pixels[y * width + x] - pixels[(height - y - 1) * width + x])
             for y in range(height) for x in range(width))
    horizontal = _repeats(pixels, width, height, horizontal=True)
    vertical = _repeats(pixels, width, height, horizontal=False)
    if max(pixels) - min(pixels) <= 16:
        pattern = "low_luminance_contrast"
    elif horizontal and vertical:
        pattern = "repeated_grid"
    elif horizontal or vertical:
        pattern = "repeated_bands"
    elif dx_total >= max(2 * dy_total, count * 5):
        pattern = "vertical_edges"
    elif dy_total >= max(2 * dx_total, count * 5):
        pattern = "horizontal_edges"
    else:
        pattern = "mixed_structure"
    return Composition(span, frame.digest, tuple(round(value * count) for value in histogram),
                       tuple(round(edges / total, 5) if total else 0.0
                             for edges, total in zip(quadrants, sample_counts, strict=True)),
                       round(1 - lr / (255 * count), 5), round(1 - tb / (255 * count), 5), pattern)


def _motion(before, after, width, height, span, previous_hash, current_hash):
    accepted = []
    examined = 0
    for y in range(_RADIUS, height - _BLOCK - _RADIUS + 1, _BLOCK):
        for x in range(_RADIUS, width - _BLOCK - _RADIUS + 1, _BLOCK):
            indices = tuple((y + dy) * width + x + dx for dy in range(_BLOCK) for dx in range(_BLOCK))
            block = tuple(before[index] for index in indices)
            examined += 1
            if max(block) - min(block) < 24:
                continue
            ranked = sorted(
                (sum(abs(value - after[index + dy * width + dx]) for value, index in zip(block, indices, strict=True)),
                 dx, dy)
                for dy in range(-_RADIUS, _RADIUS + 1) for dx in range(-_RADIUS, _RADIUS + 1)
            )
            error, dx, dy = ranked[0]
            if error <= 10 * len(block) and ranked[1][0] - error >= len(block):
                accepted.append((dx, dy))
    if not accepted:
        return None
    return Motion(span, previous_hash, current_hash, median([dx for dx, _ in accepted]),
                  median([dy for _, dy in accepted]), len(accepted), examined,
                  round(sum((dx, dy) != (0, 0) for dx, dy in accepted) / len(accepted), 5))


def measure(source: Source, frames: tuple[Frame, ...], scene: SceneReport, access: Access, *,
            cancelled=lambda: False) -> FeatureReport:
    """Measure observable sample properties, with no identity, equipment or genre inference."""
    if (not isinstance(scene, SceneReport) or scene.source != source
            or not isinstance(frames, tuple) or not 1 <= len(frames) <= 600
            or any(not isinstance(frame, Frame) or frame.width > 32 or frame.height > 32 for frame in frames)
            or len({(frame.width, frame.height) for frame in frames}) != 1
            or len(frames) != len(scene.frame_measures)):
        raise ContractError("invalid bounded visual feature input")
    digest = batch_digest(frames)
    if scene.frames_sha256 != digest:
        raise ContractError("scene and visual samples disagree")

    def check():
        if cancelled():
            raise InterruptedError("visual feature measurement cancelled")
        access.require(source, digest)

    check()
    boundaries = {shot.span.start_ms for shot in scene.shots}
    composition, motion = [], []
    previous_pixels = None
    for index, (frame, item) in enumerate(zip(frames, scene.frame_measures, strict=True)):
        if index % 8 == 0:
            check()
        if (item.frame_sha256 != frame.digest
                or item.span.start_ms != source.segment.start_ms + frame.at_ms
                or item.span.end_ms > source.segment.end_ms):
            raise ContractError("feature timestamp does not match the sampled source")
        pixels = _luma(frame)
        composition.append(_composition(frame, pixels, item.span))
        if index and item.span.start_ms not in boundaries and item.pixel_change is not None:
            previous = scene.frame_measures[index - 1]
            if not (item.flash or previous.flash):
                span = source.span(frames[index - 1].at_ms, frame.at_ms)
                flow = _motion(previous_pixels, pixels, frame.width, frame.height,
                               span, previous.frame_sha256, item.frame_sha256)
                if flow is not None:
                    motion.append(flow)
        previous_pixels = pixels
    check()
    return FeatureReport(source, digest, frames[0].width, frames[0].height, tuple(composition), tuple(motion))
