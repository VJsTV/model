"""Read-only adapters for reviewed timed analysis and catalogue assertions."""

from dataclasses import dataclass

from ..audio import AudioReport, Cue
from ..contracts import ContractError, EvidenceRef, opaque_id
from ..media_assets import canonical_digest
from ..release_policy import require_digest
from ..scenes.features import FeatureReport
from ..timed_media import Source
from . import Claim, Clip, Field


def reviewed_caption(clip: Clip, report: AudioReport, cue: Cue, review: EvidenceRef):
    """Build a candidate lexical claim after an independent caption review."""
    if (
        not isinstance(report, AudioReport)
        or not isinstance(cue, Cue)
        or report.source != clip.source
        or cue not in report.cues
        or not isinstance(review, EvidenceRef)
        or not review.reviewed
    ):
        raise ContractError("caption claim requires a matching analyzed segment and review")
    evidence = tuple(dict.fromkeys((review, report.source.extraction, cue.speech_evidence)))
    return Claim(Field.CAPTION, cue.span, cue.text, evidence, model=cue.model)


_FACTS = frozenset({"demonstrates", "verified_use", "has_aesthetic", "has_format"})


@dataclass(frozen=True, slots=True)
class ProductionBinding:
    source: Source
    production_kind: str
    production_id: str
    evidence: EvidenceRef

    def __post_init__(self):
        if not isinstance(self.source, Source) or not isinstance(self.evidence, EvidenceRef) or not self.evidence.reviewed:
            raise ContractError("production context requires reviewed source binding")
        opaque_id(self.production_kind, "production kind")
        opaque_id(self.production_id, "production ID")


def catalogue_claims(view, clip: Clip, binding: ProductionBinding | None = None):
    """Project a fresh approved GraphRead onto a production-bound clip.

    Graph claims concern the production as a whole. Their position in search
    identifies the clip carrying that context, not a measured on-screen event.
    """
    if (clip.production_id is None or not isinstance(binding, ProductionBinding)
            or (clip.source, clip.production_kind, clip.production_id)
            != (binding.source, binding.production_kind, binding.production_id)):
        return ()
    # Catalogue ownership remains with the separately reviewed graph stack.
    from ..catalog import GraphRead
    from ..catalog.contracts import Key, Kind

    if not isinstance(view, GraphRead):
        raise ContractError("catalogue bridge requires a live GraphRead")
    try:
        start = Key(Kind(clip.production_kind), clip.production_id)
    except ValueError:
        raise ContractError("unknown catalogue production kind") from None
    if start not in view.nodes:
        return ()
    rows = []
    for edge in view.links:
        if edge.source != start or edge.relation not in _FACTS:
            continue
        target = view.nodes.get(edge.target)
        if target is not None:
            rows.append(
                Claim(
                    Field.CATALOGUE,
                    clip.source.segment,
                    target.label,
                    tuple(
                        dict.fromkeys(
                            (binding.evidence, view.nodes[start].proof.evidence, edge.evidence, target.proof.evidence)
                        )
                    ),
                    f"{edge.target.kind.value}/{edge.target.id}",
                )
            )
        if len(rows) == 32:
            break
    return tuple(rows)


@dataclass(frozen=True, slots=True)
class ObservationReview:
    report_sha256: str
    evidence: EvidenceRef

    def __post_init__(self):
        require_digest(self.report_sha256)
        if not isinstance(self.evidence, EvidenceRef) or not self.evidence.reviewed:
            raise ContractError("timed analysis requires independent source review")


def reviewed_observations(clip: Clip, report: FeatureReport | AudioReport, review: ObservationReview, *, limit=12):
    """Project approved, measured intervals into the clip's lexical and facet fields."""
    if (not isinstance(report, (FeatureReport, AudioReport)) or report.source != clip.source
            or not isinstance(review, ObservationReview) or review.report_sha256 != canonical_digest(report.to_wire())
            or type(limit) is not int or not 1 <= limit <= 32):
        raise ContractError("timed observations require an exact clip and report review")
    evidence = tuple(dict.fromkeys((review.evidence, report.source.extraction)))
    if isinstance(report, FeatureReport):
        rows = [("visual", item.pattern, item.span) for item in report.composition]
        motions = [("visual", "horizontal_motion" if abs(item.dx_pixels) > abs(item.dy_pixels)
                    else "vertical_motion" if abs(item.dy_pixels) > abs(item.dx_pixels) else "diagonal_motion", item.span)
                   for item in report.motion if item.dx_pixels or item.dy_pixels]
        rows.extend(motions)
    else:
        rows = [("audio", item.label, item.span) for item in report.events]
    grouped = {}
    for domain, feature, span in rows:
        intervals = grouped.setdefault((domain, feature), [])
        if intervals and intervals[-1].end_ms == span.start_ms:
            intervals[-1] = report.source.span(intervals[-1].start_ms - report.source.segment.start_ms,
                                              span.end_ms - report.source.segment.start_ms)
        else:
            intervals.append(span)
    ordered = sorted((span.start_ms, domain, feature, span.end_ms, span.segment_id, span)
                     for (domain, feature), intervals in grouped.items() for span in intervals)
    return tuple(Claim(Field.OBSERVATION, span, f"{domain} {feature.replace('_', ' ')}", evidence,
                       f"{domain}/{feature}") for _, domain, feature, _, _, span in ordered[:limit])
