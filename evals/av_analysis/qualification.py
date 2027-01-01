"""Run an owner-admitted, fixed audiovisual evaluation on the local broker."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from statistics import median
from time import monotonic
from typing import Literal
import unicodedata

from vjstv.audio import BrokerSpeech, PCM, SpeechRegion, analyse, caption_text, language_tag
from vjstv.contracts import ContractError, EvidenceRef, opaque_id
from vjstv.inference.broker import STOP_REASONS
from vjstv.inference.client import Router
from vjstv.media_assets import canonical_digest
from vjstv.rights import RightsAction
from vjstv.scenes import BrokerVision, Frame, VisionDraft, batch_digest
from vjstv.timed_media import Access, ModelPin, PURPOSE, Source, allowed, public_source

from .replay import _edit_distance

DOMAINS = frozenset(
    {
        "vj_performance",
        "abstract_visuals",
        "digital_art",
        "projection_mapping",
        "audiovisual_concert",
        "experimental_installation",
    }
)
MAX_CASES = 256
TIMING_TOLERANCE_MS = 250


@dataclass(frozen=True, slots=True)
class ReferenceCue:
    start_ms: int
    end_ms: int
    language: str
    text: str

    def __post_init__(self):
        if (
            type(self.start_ms) is not int
            or type(self.end_ms) is not int
            or not 0 <= self.start_ms < self.end_ms
        ):
            raise ContractError("invalid reference caption interval")
        object.__setattr__(self, "language", language_tag(self.language))
        object.__setattr__(self, "text", caption_text(self.text))


@dataclass(frozen=True, slots=True)
class SpeechSample:
    pcm: PCM
    regions: tuple[SpeechRegion, ...]
    captions: tuple[ReferenceCue, ...]

    def validate(self, source: Source):
        if not isinstance(self.pcm, PCM) or self.pcm.duration_ms != source.duration_ms:
            raise ContractError("PCM and source duration must agree")
        # Validate even when every candidate is unavailable.
        for rows, record_type, cap in (
            (self.regions, SpeechRegion, 128),
            (self.captions, ReferenceCue, 256),
        ):
            if not isinstance(rows, tuple) or len(rows) > cap:
                raise ContractError("invalid reference collection")
            previous = 0
            for row in rows:
                if (
                    not isinstance(row, record_type)
                    or row.start_ms < previous
                    or row.end_ms > source.duration_ms
                ):
                    raise ContractError("reference time windows must be ordered and in range")
                previous = row.end_ms

    @property
    def digest(self):
        return self.pcm.digest


@dataclass(frozen=True, slots=True)
class VisionSample:
    frames: tuple[Frame, ...]
    selected_index: int
    observation: VisionDraft

    def validate(self, source: Source):
        if (
            not isinstance(self.frames, tuple)
            or not 1 <= len(self.frames) <= 32
            or type(self.selected_index) is not int
            or not 0 <= self.selected_index < len(self.frames)
            or not isinstance(self.observation, VisionDraft)
        ):
            raise ContractError("invalid vision reference")
        previous = -1
        for frame in self.frames:
            if not isinstance(frame, Frame) or not previous < frame.at_ms < source.duration_ms:
                raise ContractError("vision reference frames must be ordered and in range")
            previous = frame.at_ms
        if self.observation.tag == "visible_text" and self.observation.visible_text is None:
            raise ContractError("an OCR reference requires a reviewed text label")

    @property
    def digest(self):
        return batch_digest(self.frames)


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    domain: str
    source: Source
    reference: EvidenceRef
    sample: SpeechSample | VisionSample
    input_sha256: str = field(init=False)

    def __post_init__(self):
        opaque_id(self.id, "evaluation case ID")
        if (
            not isinstance(self.domain, str)
            or self.domain not in DOMAINS
            or not isinstance(self.source, Source)
            or not isinstance(self.reference, EvidenceRef)
            or not self.reference.reviewed
            or not isinstance(self.sample, (SpeechSample, VisionSample))
        ):
            raise ContractError("a case requires reviewed evidence and a known performance domain")
        self.sample.validate(self.source)
        object.__setattr__(self, "input_sha256", self.sample.digest)

    @property
    def modality(self):
        return "speech" if isinstance(self.sample, SpeechSample) else "vision"

    def fingerprint_data(self):
        sample = self.sample
        annotation = (
            {
                "regions": [asdict(item) for item in sample.regions],
                "captions": [asdict(item) for item in sample.captions],
            }
            if isinstance(sample, SpeechSample)
            else {"frame": sample.selected_index, "observation": asdict(sample.observation)}
        )
        return {
            "id": self.id,
            "domain": self.domain,
            "source": self.source.wire(),
            "evidence": asdict(self.reference),
            "input_digest": self.input_sha256,
            "annotation": annotation,
        }


@dataclass(frozen=True, slots=True)
class Suite:
    cases: tuple[Case, ...]
    approval: EvidenceRef
    synthetic: bool
    digest: str = field(init=False)

    def __post_init__(self):
        if (
            not isinstance(self.cases, tuple)
            or not 1 <= len(self.cases) <= MAX_CASES
            or not all(isinstance(item, Case) for item in self.cases)
            or len({item.id for item in self.cases}) != len(self.cases)
            or not isinstance(self.approval, EvidenceRef)
            or not self.approval.reviewed
            or type(self.synthetic) is not bool
        ):
            raise ContractError("invalid reviewed evaluation suite")

        object.__setattr__(
            self,
            "digest",
            canonical_digest(
                {
                    "schema_version": "1",
                    "cases": [case.fingerprint_data() for case in self.cases],
                    "approval": asdict(self.approval),
                    "synthetic": self.synthetic,
                }
            ),
        )


@dataclass(frozen=True, slots=True)
class Candidate:
    id: str
    modality: Literal["speech", "vision", "audio_embedding"]
    router: Router | None = None
    pin: ModelPin | None = None
    blocked_reason: str | None = None

    def __post_init__(self):
        opaque_id(self.id, "evaluation candidate ID")
        if self.modality not in ("speech", "vision", "audio_embedding"):
            raise ContractError("invalid evaluation modality")
        if self.router is None and self.pin is None:
            if self.blocked_reason is None:
                raise ContractError("unavailable candidate requires a reason")
            opaque_id(self.blocked_reason, "candidate availability reason")
            return
        if (
            not isinstance(self.router, Router)
            or not isinstance(self.pin, ModelPin)
            or self.id != self.pin.candidate
            or self.blocked_reason is not None
            or self.modality == "audio_embedding"
        ):
            raise ContractError("candidate requires an approved local speech or vision route")


def _case_rights(case: Case, access: Access):
    sample = case.sample
    if not public_source(case.source) or not allowed(access.evidence_allowed, case.reference):
        raise PermissionError("evaluation input or reference is outside current admission")
    action = RightsAction.TRANSCRIBE if isinstance(sample, SpeechSample) else RightsAction.EDIT
    access.require(case.source, case.input_sha256, action)
    if isinstance(sample, SpeechSample) and any(
        not allowed(access.evidence_allowed, region.evidence) for region in sample.regions
    ):
        raise PermissionError("reference speech gate is outside current admission")


class _MeteredRouter(Router):
    """Delegate unchanged requests and retain only local broker counters."""

    def __init__(self, router):
        self.router = router
        self.calls = []

    def infer(self, raw, *, cancelled=None):
        started = monotonic()
        result = self.router.infer(raw, cancelled=cancelled)
        elapsed = round((monotonic() - started) * 1000, 3)
        status = result.get("status")
        if status != "completed" and status not in STOP_REASONS:
            status = "invalid_output"
        metrics = result.get("metrics", {}) if status == "completed" else {}
        self.calls.append(
            {
                "status": status,
                "wall_ms": elapsed,
                **{
                    name: metrics.get(name)
                    for name in (
                        "input_tokens",
                        "output_tokens",
                        "load_ms",
                        "first_token_ms",
                        "peak_worker_rss_bytes",
                        "peak_process_tree_rss_bytes",
                        "peak_device_bytes",
                    )
                },
            }
        )
        return result


def _tokens(text, language):
    clean = "".join(
        char if unicodedata.category(char)[0] in "LMN" else " "
        for char in unicodedata.normalize("NFC", text).casefold()
    )
    if language.split("-")[0] in {"ja", "zh", "yue"}:
        return list("".join(clean.split()))
    return clean.split()


def _align_intervals(reference, actual):
    """Maximize ordered interval matches, then minimize total endpoint error."""
    # Store aggregate values instead of copying paths on every DP cell.
    previous = [(0, 0, 0)] * (len(actual) + 1)

    def preference(result):
        count, start_sum, end_sum = result
        return count, -(start_sum + end_sum), -start_sum

    for start, end, language in reference:
        current = [(0, 0, 0)]
        for index, (observed_start, observed_end, observed_language) in enumerate(actual, 1):
            options = [previous[index], current[-1]]
            start_error, end_error = abs(start - observed_start), abs(end - observed_end)
            if language == observed_language and max(start_error, end_error) <= TIMING_TOLERANCE_MS:
                matched, starts, ends = previous[index - 1]
                options.append((matched + 1, starts + start_error, ends + end_error))
            current.append(max(options, key=preference))
        previous = current
    return previous[-1]


def _speech_score(sample, report, calls):
    reference, actual = sample.captions, report.cues
    languages = sorted({row.language for row in (*reference, *actual)})
    errors_by_language = {}
    for language in languages:
        expected = _tokens(
            " ".join(row.text for row in reference if row.language == language), language
        )
        observed = _tokens(
            " ".join(row.text for row in actual if row.language == language), language
        )
        errors_by_language[language] = {
            "unit": "character" if language.split("-")[0] in {"ja", "zh", "yue"} else "word",
            "edits": _edit_distance(expected, observed),
            "reference_units": len(expected),
        }
    origin = report.source.segment.start_ms
    count, start_sum, end_sum = _align_intervals(
        [(row.start_ms, row.end_ms, row.language) for row in reference],
        [(row.span.start_ms - origin, row.span.end_ms - origin, row.language) for row in actual],
    )
    return {
        "reference_cues": len(reference),
        "output_cues": len(actual),
        "false_speech": not reference and bool(actual),
        "speech_abstained": bool(reference) and not actual,
        "backend_cues": sum(cue.alignment == "backend" for cue in actual),
        "window_cues": sum(cue.alignment == "window" for cue in actual),
        "timed_match_count": count,
        "start_error_ms_sum": start_sum,
        "end_error_ms_sum": end_sum,
        "gated_without_request": not calls,
        "errors_by_language": errors_by_language,
    }


def _vision_score(reference, output):
    expected = reference.visible_text
    actual = output.visible_text if output is not None else None
    clean_expected = " ".join(unicodedata.normalize("NFC", expected or "").split())
    clean_actual = " ".join(unicodedata.normalize("NFC", actual or "").split())
    return {
        "tag_match": output is not None and output.tag == reference.tag,
        "ocr_reference_chars": len(clean_expected),
        "ocr_edits": _edit_distance(clean_expected, clean_actual),
        "false_visible_text": not clean_expected and bool(clean_actual),
        "vision_abstained": output is None,
    }


def _resources(calls):
    good = [item for item in calls if item["status"] == "completed"]

    def calculate(name, formula):
        values = [item[name] for item in good if item[name] is not None]
        return round(formula(values), 3) if values else None

    load = calculate("load_ms", median)
    first = calculate("first_token_ms", median)
    wall = sum(item["wall_ms"] for item in good)
    tokens = calculate("output_tokens", sum)
    return {
        "requests": len(calls),
        "completed": len(good),
        "failures": dict(
            sorted(
                Counter(call["status"] for call in calls if call["status"] != "completed").items()
            )
        ),
        "median_wall_ms": calculate("wall_ms", median),
        "median_load_ms": load,
        "median_first_token_ms": first,
        "output_tokens": tokens,
        "output_tokens_per_wall_second": round(tokens * 1000 / wall, 3)
        if tokens is not None and wall
        else None,
        "peak_worker_rss_bytes": calculate("peak_worker_rss_bytes", max),
        "peak_process_tree_rss_bytes": calculate("peak_process_tree_rss_bytes", max),
        "peak_device_bytes": calculate("peak_device_bytes", max),
    }


def _speech_summary(rows):
    edits, units = Counter(), Counter()
    units_by_language = {}
    for row in rows:
        for language, counts in row["errors_by_language"].items():
            edits[language] += counts["edits"]
            units[language] += counts["reference_units"]
            units_by_language[language] = counts["unit"]
    matches = sum(row["timed_match_count"] for row in rows)
    return {
        "cases": len(rows),
        "gated_without_request": sum(row["gated_without_request"] for row in rows),
        "false_speech_cases": sum(row["false_speech"] for row in rows),
        "speech_abstentions": sum(row["speech_abstained"] for row in rows),
        "reference_cues": sum(row["reference_cues"] for row in rows),
        "timed_matches": matches,
        "window_cues": sum(row["window_cues"] for row in rows),
        "backend_cues": sum(row["backend_cues"] for row in rows),
        "mean_start_error_ms": round(sum(row["start_error_ms_sum"] for row in rows) / matches, 3)
        if matches
        else None,
        "mean_end_error_ms": round(sum(row["end_error_ms_sum"] for row in rows) / matches, 3)
        if matches
        else None,
        "language_error_rates": {
            language: {
                "unit": units_by_language[language],
                "edits": edits[language],
                "reference_units": count,
                "error_rate": round(edits[language] / count, 6) if count else None,
            }
            for language, count in sorted(units.items())
        },
    }


def _vision_summary(rows):
    chars = sum(row["ocr_reference_chars"] for row in rows)
    edits = sum(row["ocr_edits"] for row in rows)
    return {
        "cases": len(rows),
        "tag_matches": sum(row["tag_match"] for row in rows),
        "ocr_reference_chars": chars,
        "ocr_edits": edits,
        "ocr_character_error_rate": round(edits / chars, 6) if chars else None,
        "false_visible_text_cases": sum(row["false_visible_text"] for row in rows),
        "vision_abstentions": sum(row["vision_abstained"] for row in rows),
    }


def _candidate_report(suite, candidate, access, verify_suite, cancelled):
    base = {"id": candidate.id, "modality": candidate.modality}
    cases = [case for case in suite.cases if case.modality == candidate.modality]

    def blocked(reason):
        return base | {"state": "unqualified", "reason": reason}

    if candidate.router is None:
        return blocked(candidate.blocked_reason)
    if not cases:
        return blocked("no_reviewed_cases")
    route = candidate.router.routes.get((candidate.modality, PURPOSE))
    pin = candidate.pin
    if route is None or route.manifest.digest != pin.broker_digest:
        return blocked("pinned_route_unavailable")
    manifest = route.manifest
    if (
        manifest.model_id != candidate.id
        or manifest.license_review != pin.license_review.evidence_id
    ):
        return blocked("manifest_review_mismatch")
    if manifest.engine == "fixture" and not suite.synthetic:
        return blocked("fixture_runtime_requires_synthetic_cases")
    route_metadata = {
        "manifest_sha256": pin.manifest_sha256,
        "engine": manifest.engine,
        "hardware_target": manifest.target,
        "quantization": manifest.quantization,
        "packages": dict(manifest.packages),
        "limits": asdict(manifest.limits),
    }
    meter = _MeteredRouter(candidate.router)
    adapter = (BrokerSpeech if candidate.modality == "speech" else BrokerVision)(meter, pin)
    scores = []

    def verify_case(case):
        verify_suite()
        _case_rights(case, access)

    try:
        for case in cases:
            verify_case(case)
            access.require_model(pin, case.source)
            sample = case.sample
            begin = len(meter.calls)
            if isinstance(sample, SpeechSample):
                observation = analyse(
                    case.source,
                    sample.pcm,
                    access,
                    speech=adapter,
                    regions=sample.regions,
                    cancelled=cancelled,
                )
                score = _speech_score(sample, observation, meter.calls[begin:])
            else:
                try:
                    output = adapter.describe(
                        sample.frames[sample.selected_index], case.source, cancelled
                    )
                except ContractError:
                    output = None
                score = _vision_score(sample.observation, output)
                score["invalid_observation"] = output is None and any(
                    call["status"] == "completed" for call in meter.calls[begin:]
                )
            verify_case(case)
            access.require_model(pin, case.source)
            scores.append(
                {
                    "id": case.id,
                    "domain": case.domain,
                    "status": [call["status"] for call in meter.calls[begin:]],
                    **score,
                }
            )
    except PermissionError:
        # A reference or source withdrawal aborts the suite. A model-only withdrawal discards this candidate.
        verify_case(case)
        return blocked("model_admission_unavailable")

    resources = _resources(meter.calls)
    if resources["completed"] == 0:
        state, reason = "unqualified", "no_completed_model_requests"
    elif manifest.engine == "fixture" or suite.synthetic:
        state, reason = "synthetic_measurement", None
    else:
        state, reason = "local_measurement", None
    if state != "unqualified":
        incomplete = bool(resources["failures"]) or any(
            row.get("invalid_observation", False) for row in scores
        )
        if incomplete:
            state, reason = "incomplete_measurement", "one_or_more_requests_failed_validation"
    summarize = _speech_summary if candidate.modality == "speech" else _vision_summary
    quality = (
        None
        if state == "unqualified"
        else {
            "overall": summarize(scores),
            "by_domain": {
                domain: summarize([row for row in scores if row["domain"] == domain])
                for domain in sorted({row["domain"] for row in scores})
            },
        }
    )
    return base | {
        "state": state,
        "reason": reason,
        "route": route_metadata,
        "resources": resources,
        "cases": scores,
        "quality": quality,
    }


def run_comparison(
    suite: Suite,
    candidates: tuple[Candidate, ...],
    access: Access,
    *,
    suite_allowed,
    cancelled=lambda: False,
):
    """Run on already configured local routes. The report omits text, image and audio payloads."""
    if (
        not isinstance(suite, Suite)
        or not isinstance(candidates, tuple)
        or not 1 <= len(candidates) <= 16
        or not all(isinstance(item, Candidate) for item in candidates)
        or len({item.id for item in candidates}) != len(candidates)
    ):
        raise ContractError("invalid audiovisual candidate set")

    def verify():
        if cancelled():
            raise InterruptedError("audiovisual evaluation cancelled")
        if not (
            allowed(access.evidence_allowed, suite.approval)
            and allowed(suite_allowed, suite.digest, suite.approval)
        ):
            raise PermissionError("suite digest is outside current evaluation admission")

    verify()
    for case in suite.cases:
        _case_rights(case, access)
    results = [
        _candidate_report(suite, candidate, access, verify, cancelled) for candidate in candidates
    ]
    verify()
    for case in suite.cases:
        _case_rights(case, access)
    for index, (candidate, report) in enumerate(zip(candidates, results)):
        if "route" not in report:
            continue
        try:
            for case in suite.cases:
                if case.modality == candidate.modality:
                    access.require_model(candidate.pin, case.source)
        except PermissionError:
            results[index] = {
                "id": candidate.id,
                "modality": candidate.modality,
                "state": "unqualified",
                "reason": "model_admission_unavailable",
            }
    return {
        "schema_version": "1",
        "suite_sha256": suite.digest,
        "synthetic": suite.synthetic,
        "timing_tolerance_ms": TIMING_TOLERANCE_MS,
        "candidates": results,
    }
