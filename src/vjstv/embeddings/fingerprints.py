"""Reviewed temporal fingerprints yield duplicate candidates only."""

from dataclasses import dataclass

from ..contracts import ContractError
from ..release_policy import require_digest
from ..rights import RightsAction
from ..scenes import SceneReport
from ..timed_media import Access, Source
from .index import Dependency, Revocations, evidence_key, grant_key


@dataclass(frozen=True, slots=True)
class Timeline:
    source: Source
    frames_sha256: str
    step_ms: int
    samples: tuple[tuple[int, str], ...]

    def __post_init__(self):
        require_digest(self.frames_sha256)
        if (
            not isinstance(self.source, Source)
            or type(self.step_ms) is not int
            or self.step_ms <= 0
            or not isinstance(self.samples, tuple)
            or not 1 <= len(self.samples) <= 128
        ):
            raise ContractError("invalid temporal fingerprint")
        previous = None
        for offset, fingerprint in self.samples:
            if (
                type(offset) is not int
                or not 0 <= offset < self.source.duration_ms
                or previous is not None
                and offset - previous != self.step_ms
            ):
                raise ContractError("fingerprint samples require a regular in-range clock")
            require_digest(fingerprint)
            previous = offset

    @classmethod
    def from_scenes(cls, report: SceneReport, *, step_ms: int):
        return cls(
            report.source,
            report.frames_sha256,
            step_ms,
            tuple(
                (frame.span.start_ms - report.source.segment.start_ms, frame.frame_sha256)
                for frame in report.frame_measures
            ),
        )


@dataclass(frozen=True, slots=True)
class DuplicateCandidate:
    left_start_ms: int
    right_start_ms: int
    offset_ms: int
    aligned_samples: int


def find_shift(left: Timeline, right: Timeline, access: Access, revocations: Revocations):
    """Align a contiguous run of at least three distinct approved fingerprints."""
    if left.step_ms != right.step_ms:
        return None

    def check():
        denied = revocations.snapshot()
        for timeline in (left, right):
            source = timeline.source
            if denied & {
                (Dependency.ASSET, source.asset_sha256),
                (Dependency.GRANT, grant_key(source)),
                (Dependency.EVIDENCE, evidence_key(source.extraction)),
            }:
                raise PermissionError("temporal fingerprint has been withdrawn")
            access.require(source, timeline.frames_sha256, RightsAction.EDIT)
        return denied

    initial = check()
    step = left.step_ms
    indexed = dict(right.samples)
    alignments = {}
    for a, first in left.samples:
        for b, second in right.samples:
            if first == second:
                alignments.setdefault(b - a, set()).add(a)
    best = None
    left_origin = left.source.segment.start_ms
    right_origin = right.source.segment.start_ms
    for offset, paired in sorted(alignments.items()):
        for start in sorted(paired):
            if start - step in paired:
                continue
            end, distinct = start, set()
            while end in paired:
                distinct.add(indexed[end + offset])
                end += step
            size = (end - start) // step
            if len(distinct) >= 3 and (best is None or size > best.aligned_samples):
                best = DuplicateCandidate(
                    left_origin + start,
                    right_origin + start + offset,
                    right_origin - left_origin + offset,
                    size,
                )
    if initial != check():
        raise PermissionError("temporal authorization changed during matching")
    return best
