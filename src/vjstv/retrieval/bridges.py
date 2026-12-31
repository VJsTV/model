"""Read-only adapters for reviewed timed analysis and catalogue assertions."""

from ..audio import AudioReport, Cue
from ..contracts import ContractError, EvidenceRef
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


def catalogue_claims(view, clip: Clip):
    """Project a fresh approved GraphRead onto a production-bound clip.

    Graph claims concern the production as a whole. Their position in search
    identifies the clip carrying that context, not a measured on-screen event.
    """
    if clip.production_id is None:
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
                            (view.nodes[start].proof.evidence, edge.evidence, target.proof.evidence)
                        )
                    ),
                    f"{edge.target.kind.value}/{edge.target.id}",
                )
            )
        if len(rows) == 32:
            break
    return tuple(rows)
