"""Bounded PCM measurements and reviewable multilingual speech drafts."""

from __future__ import annotations

from array import array
from base64 import b64encode
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from io import BytesIO
from math import sqrt
import re
import sys
from typing import Callable, Protocol
import unicodedata
import wave
from xml.sax.saxutils import escape

from ..contracts import ContractError, EvidenceRef
from ..inference.client import Router
from ..media import Segment
from ..media_assets import canonical_digest
from ..media_catalog import _wire
from ..rights import RightsAction
from ..timed_media import Access, ModelPin, Source, allowed, public_source

_RATE = 16000
_WINDOW_MS = 100
_MAX_MS = 600_000
_MAX_SPEECH_WINDOWS = 128
_LANGUAGE = re.compile(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,4}")


def language_tag(value):
    if not isinstance(value, str) or not _LANGUAGE.fullmatch(value):
        raise ContractError("invalid caption language")
    return value.lower()


def caption_text(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 1024
        or any(unicodedata.category(char) in {"Cc", "Cs"} for char in value)
    ):
        raise ContractError("invalid caption text")
    return unicodedata.normalize("NFC", value.strip())


@dataclass(frozen=True, slots=True)
class PCM:
    samples: bytes

    def __post_init__(self):
        if (
            type(self.samples) is not bytes
            or not 32 <= len(self.samples) <= _MAX_MS * 32
            or len(self.samples) % 32
        ):
            raise ContractError("expected bounded mono PCM16 at 16 kHz, aligned to milliseconds")

    @property
    def digest(self):
        return sha256(self.samples).hexdigest()

    @property
    def duration_ms(self):
        return len(self.samples) // 32

    def wav(self):
        stream = BytesIO()
        with wave.open(stream, "wb") as target:
            target.setparams((1, 2, _RATE, 0, "NONE", "not compressed"))
            target.writeframes(self.samples)
        return stream.getvalue()


@dataclass(frozen=True, slots=True)
class SpeechRegion:
    """Reviewed speech activity annotation on the extraction clock."""

    start_ms: int
    end_ms: int
    evidence: EvidenceRef
    language: str | None = None

    def __post_init__(self):
        if (
            type(self.start_ms) is not int
            or type(self.end_ms) is not int
            or not 0 <= self.start_ms < self.end_ms <= self.start_ms + 6000
        ):
            raise ContractError("speech window must span up to six seconds")
        if not isinstance(self.evidence, EvidenceRef) or not self.evidence.reviewed:
            raise ContractError("speech activity requires reviewed evidence")
        if self.language is not None:
            object.__setattr__(self, "language", language_tag(self.language))


@dataclass(frozen=True, slots=True)
class Utterance:
    start_ms: int
    end_ms: int
    language: str
    confidence: float | None
    text: str
    alignment: str = "backend"

    def __post_init__(self):
        if (
            type(self.start_ms) is not int
            or type(self.end_ms) is not int
            or not 0 <= self.start_ms < self.end_ms
        ):
            raise ContractError("invalid speech alignment")
        object.__setattr__(self, "language", language_tag(self.language))
        object.__setattr__(self, "text", caption_text(self.text))
        if self.confidence is not None and (
            type(self.confidence) not in (int, float) or not 0 <= self.confidence <= 1
        ):
            raise ContractError("invalid language confidence")
        if self.alignment not in {"backend", "window"}:
            raise ContractError("unsupported speech alignment")


class SpeechAdapter(Protocol):
    pin: ModelPin

    def transcribe(
        self, audio: PCM, region: SpeechRegion, source: Source, cancelled: Callable[[], bool]
    ) -> tuple[Utterance, ...]: ...


class BrokerSpeech:
    """Adapt the text-only local speech route at reviewed window granularity."""

    def __init__(self, router: Router, pin: ModelPin):
        if not isinstance(router, Router):
            raise ContractError("speech adapter requires the local broker")
        self.router, self.pin = router, pin

    def transcribe(self, audio, region, source, cancelled):
        if region.language is None or not public_source(source):
            return ()
        trace = canonical_digest(
            (audio.digest, source.asset_sha256, region.start_ms, region.end_ms)
        )
        result = self.router.infer(
            {
                "schema_version": "2",
                "op": "infer",
                "classification": "PUBLIC",
                "trace_id": trace,
                "model_digest": self.pin.manifest_sha256,
                "purpose": source.rights.scope.purpose,
                "capability": "speech",
                "prompt": "Transcribe the admitted speech window in its original language.",
                "output_tokens": 256,
                "timeout_ms": 10000,
                "functions": {},
                "output_schema": None,
                "media": {"mime": "audio/wav", "data": b64encode(audio.wav()).decode("ascii")},
            },
            cancelled=cancelled,
        )
        if result.get("status") != "completed" or not result.get("output"):
            return ()
        return (Utterance(0, audio.duration_ms, region.language, None, result["output"], "window"),)


@dataclass(frozen=True, slots=True)
class AudioEvent:
    span: Segment
    label: str
    rms: float
    peak: float


@dataclass(frozen=True, slots=True)
class Cue:
    span: Segment
    language: str
    text: str
    alignment: str
    speech_evidence: EvidenceRef
    model: ModelPin
    language_confidence: float | None


@dataclass(frozen=True, slots=True)
class AudioReport:
    source: Source
    pcm_sha256: str
    events: tuple[AudioEvent, ...]
    cues: tuple[Cue, ...]
    abstentions: tuple[Segment, ...]
    revision: int = 1
    correction_review: EvidenceRef | None = None

    def to_wire(self):
        return {"schema_version": "1", **_wire(asdict(self)), "source": self.source.wire()}


def _signal(samples):
    values = array("h")
    values.frombytes(samples)
    if sys.byteorder != "little":
        values.byteswap()
    rms = sqrt(sum(value * value for value in values) / len(values)) / 32768
    peak = max(map(abs, values)) / 32768
    return rms, peak


def _events(source, pcm, check):
    events = []
    previous = None
    for start in range(0, pcm.duration_ms, _WINDOW_MS):
        if start % 1000 == 0:
            check()
        end = min(start + _WINDOW_MS, pcm.duration_ms)
        rms, peak = _signal(pcm.samples[start * 32 : end * 32])
        if peak <= 0.015:
            label = "silence"
        elif peak >= 0.30 and peak >= 4 * rms:
            label = "transient"
        elif previous is not None and abs(rms - previous) >= 0.12:
            label = "level_rise" if rms > previous else "level_drop"
        else:
            label = "audio_present"
        if label == "silence" and previous is not None and previous >= 0.12:
            events.append(
                AudioEvent(source.span(start, end), "level_drop", round(rms, 5), round(peak, 5))
            )
        if label == "silence" and events and events[-1].label == label:
            head = events.pop()
            span = source.span(head.span.start_ms - source.segment.start_ms, end)
            events.append(
                AudioEvent(
                    span, label, max(head.rms, round(rms, 5)), max(head.peak, round(peak, 5))
                )
            )
        else:
            events.append(AudioEvent(source.span(start, end), label, round(rms, 5), round(peak, 5)))
        previous = rms
    return tuple(events)


def analyse(
    source: Source,
    pcm: PCM,
    access: Access,
    *,
    speech: SpeechAdapter | None = None,
    regions: tuple[SpeechRegion, ...] = (),
    cancelled=lambda: False,
):
    if (
        not isinstance(pcm, PCM)
        or pcm.duration_ms != source.duration_ms
        or len(regions) > _MAX_SPEECH_WINDOWS
    ):
        raise ContractError("PCM and source duration must agree")
    digest = pcm.digest
    cursor = 0
    for region in regions:
        if (
            not isinstance(region, SpeechRegion)
            or region.start_ms < cursor
            or region.end_ms > pcm.duration_ms
        ):
            raise ContractError("speech windows must be ordered, disjoint and in range")
        cursor = region.end_ms

    def check(*actions):
        if cancelled():
            raise InterruptedError("audio analysis cancelled")
        access.require(source, digest, *actions)

    check()
    events = _events(source, pcm, check)
    cues, abstentions = [], []
    for region in regions:
        span = source.span(region.start_ms, region.end_ms)
        excerpt = PCM(pcm.samples[region.start_ms * 32 : region.end_ms * 32])
        if (
            speech is None
            or not allowed(access.evidence_allowed, region.evidence)
            or _signal(excerpt.samples)[1] <= 0.015
        ):
            abstentions.append(span)
            continue
        check(RightsAction.TRANSCRIBE)
        access.require_model(speech.pin, source)
        try:
            utterances = speech.transcribe(excerpt, region, source, cancelled)
            local = _align(source, region, speech.pin, utterances)
        except (ContractError, OSError, TimeoutError):
            local = ()
        check(RightsAction.TRANSCRIBE)
        access.require_model(speech.pin, source)
        if local:
            cues.extend(local)
        else:
            abstentions.append(span)
    check(RightsAction.TRANSCRIBE) if cues else check()
    for cue in cues:
        access.require_model(cue.model, source)
        if not allowed(access.evidence_allowed, cue.speech_evidence):
            raise PermissionError("speech evidence changed during analysis")
    return AudioReport(source, digest, events, tuple(cues), tuple(abstentions))


def _align(source, region, model, drafts):
    if not isinstance(drafts, tuple) or len(drafts) > 32:
        raise ContractError("invalid speech response")
    result = []
    cursor = 0
    for draft in drafts:
        if (
            not isinstance(draft, Utterance)
            or draft.start_ms < cursor
            or draft.end_ms > region.end_ms - region.start_ms
        ):
            raise ContractError("invalid ordered speech cues")
        cursor = draft.end_ms
        if region.language and region.language != draft.language:
            continue
        if (draft.confidence is None and not region.language) or (
            draft.confidence is not None and draft.confidence < 0.8
        ):
            continue
        span = source.span(region.start_ms + draft.start_ms, region.start_ms + draft.end_ms)
        result.append(
            Cue(
                span,
                draft.language,
                draft.text,
                draft.alignment,
                region.evidence,
                model,
                draft.confidence,
            )
        )
    return tuple(result)


def _require_caption_rights(report, access, *, editing=False):
    scopes = (RightsAction.TRANSCRIBE, RightsAction.EDIT) if editing else (RightsAction.TRANSCRIBE,)
    access.require(report.source, report.pcm_sha256, *scopes)
    for cue in report.cues:
        access.require_model(cue.model, report.source)
        if not allowed(access.evidence_allowed, cue.speech_evidence):
            raise PermissionError("caption source evidence is unavailable")
    if report.correction_review is not None and not allowed(
        access.evidence_allowed, report.correction_review
    ):
        raise PermissionError("caption correction approval is unavailable")


def correct(
    report, expected_digest: str, changes: dict[str, str], review: EvidenceRef, access: Access
):
    _require_caption_rights(report, access, editing=True)
    if canonical_digest(report.to_wire()) != expected_digest:
        raise ContractError("caption version changed")
    if (
        not isinstance(review, EvidenceRef)
        or not review.reviewed
        or not allowed(access.evidence_allowed, review)
    ):
        raise PermissionError("caption correction requires reviewed evidence")
    if not changes or changes.keys() - {cue.span.segment_id for cue in report.cues}:
        raise ContractError("caption corrections require known cue IDs")
    cues = tuple(
        replace(cue, text=caption_text(changes.get(cue.span.segment_id, cue.text)))
        for cue in report.cues
    )
    return replace(report, cues=cues, revision=report.revision + 1, correction_review=review)


def webvtt(
    report: AudioReport, access: Access, *, source_in_ms=0, edition_in_ms=0, duration_ms=None
):
    """Project complete cues through an edit offset; require review for clipped cues."""
    _require_caption_rights(report, access, editing=True)
    if any(type(value) is not int or value < 0 for value in (source_in_ms, edition_in_ms)):
        raise ContractError("invalid edition clock")
    if duration_ms is not None and (type(duration_ms) is not int or duration_ms <= 0):
        raise ContractError("invalid edition window")
    out = ["WEBVTT", ""]
    for cue in report.cues:
        start, end = cue.span.start_ms - source_in_ms, cue.span.end_ms - source_in_ms
        if end <= 0 or duration_ms is not None and start >= duration_ms:
            continue
        if start < 0 or duration_ms is not None and end > duration_ms:
            raise ContractError("caption cut requires editorial review")
        if len(cue.text) * 1000 > (end - start) * 20:
            raise ContractError("caption reading speed requires editorial review")
        out.extend(
            (
                cue.span.segment_id,
                f"{_vtt_time(start + edition_in_ms)} --> {_vtt_time(end + edition_in_ms)}",
                f"<lang {cue.language}>{escape(cue.text)}</lang>",
                "",
            )
        )
    _require_caption_rights(report, access, editing=True)
    return "\n".join(out) + "\n"


def _vtt_time(ms):
    seconds, fraction = divmod(ms, 1000)
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:02}:{minute:02}:{sec:02}.{fraction:03}"
