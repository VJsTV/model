"""Deterministic offline fixture inference: no network or model weight required."""
from __future__ import annotations
from .contracts import ModelRequest, ModelResult, SourceRef, Trace, TraceOutcome, Visibility
from .index import EvidenceIndex


class OfflineGateway:
    def __init__(self, index: EvidenceIndex) -> None:
        self.index = index

    def answer(self, request: ModelRequest) -> ModelResult:
        return self.answer_with_trace(request)[0]

    def answer_with_trace(self, request: ModelRequest) -> tuple[ModelResult, Trace]:
        # A caller cannot pass arbitrary citations without matching current evidence.
        entries = [self.index.lookup(key) for key in request.evidence_ids]
        permitted = [(ref, content) for entry in entries if entry is not None
                     for ref, content in [entry] if ref.reviewed and ref.classification is Visibility.PUBLIC]
        if len(permitted) != len(request.evidence_ids) or not permitted:
            result = ModelResult(request.trace_id, "Insufficient admitted evidence; no answer.", (), True)
            return result, Trace(result.trace_id, result.provider, TraceOutcome.EVIDENCE_DENIED, ())
        # This is deliberately not a generative model. The first admitted fixture is quoted,
        # with its current source citation, so users can inspect actual provenance.
        ref, content = permitted[0]
        result = ModelResult(request.trace_id, content, (ref.evidence_id,), False)
        trace = Trace(result.trace_id, result.provider, TraceOutcome.GROUNDED,
                      (SourceRef(ref.evidence_id, ref.source_revision),))
        return result, trace
