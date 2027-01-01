"""Rights-gated admission, quarantine and derivative receipts for the offline worker."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import re
from shutil import rmtree
from time import monotonic

from ..contracts import ContractError, Decision, EvidenceRef, opaque_id, require_version
from ..media import MediaState
from ..media_assets import Asset, ObjectRef, StorageClass, canonical_digest, parse_object
from ..media_storage import IntegrityError, LocalObjectStore, copy_verified
from ..probe import reconcile
from ..processing import Container, Processor, Recipe, plan
from ..processing.worker import ProcessingError, check_stop
from ..rights import RightsAction, RightsUse
from ..rights_policy import RightsEngine
from .queue import JobQueue, State

ROUTE = "/offline/media"
PURPOSE = "media_processing"


@dataclass(frozen=True, slots=True)
class Request:
    asset: Asset
    container: Container
    recipe: Recipe
    analysis: RightsUse
    editing: RightsUse

    def __post_init__(self):
        if (
            not isinstance(self.asset, Asset)
            or not isinstance(self.container, Container)
            or self.container is Container.PNG
            or not isinstance(self.recipe, Recipe)
            or not isinstance(self.analysis, RightsUse)
            or not isinstance(self.editing, RightsUse)
        ):
            raise ContractError("invalid media admission request")
        use = self.analysis
        if (
            use.scope.action is not RightsAction.ANALYZE
            or use.scope.route != ROUTE
            or use.scope.purpose != PURPOSE
            or self.editing != replace(use, scope=replace(use.scope, action=RightsAction.EDIT))
            or self.asset.object.scope.grant_revision != use.agreement_revision
            or self.asset.object.storage_class
            not in (StorageClass.QUARANTINE, StorageClass.ORIGINAL, StorageClass.PRESERVATION)
        ):
            raise ContractError(
                "media job requires matching analysis and edit authority for the pinned source grant"
            )

    @property
    def id(self):
        return canonical_digest(
            {
                "schema_version": "1",
                "recipe_revision": "sdr-v1",
                "recipe": self.recipe,
                "asset": self.asset.to_wire(),
                "container": self.container,
                "analysis": self.analysis.to_wire(),
                "editing": self.editing.to_wire(),
            }
        )

    def to_wire(self):
        return {
            "schema_version": "1",
            "asset": self.asset.to_wire(),
            "container": self.container,
            "recipe": self.recipe,
            "analysis": self.analysis.to_wire(),
            "editing": self.editing.to_wire(),
        }

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict) or raw.keys() != {
            "schema_version",
            "asset",
            "container",
            "recipe",
            "analysis",
            "editing",
        }:
            raise ContractError("invalid media admission fields")
        require_version(raw["schema_version"])
        try:
            return cls(
                Asset.parse(raw["asset"]),
                Container(raw["container"]),
                Recipe(raw["recipe"]),
                RightsUse.parse(raw["analysis"]),
                RightsUse.parse(raw["editing"]),
            )
        except (ValueError, KeyError, TypeError):
            raise ContractError("invalid media admission values") from None


def _allowed(check, *values):
    try:
        return check(*values) is True
    except Exception:
        return False


class _GuardedReader:
    def __init__(self, source, stop):
        self._source = source
        self._stop = stop

    def read(self, size=-1):
        check_stop(self._stop)
        value = self._source.read(min(size, 1024**2) if size >= 0 else 1024**2)
        check_stop(self._stop)
        return value


_REVIEWABLE = {
    "byte_quota",
    "container_mismatch",
    "duration_outside_profile",
    "unsupported_stream_configuration",
    "unsupported_codec",
    "resolution_outside_profile",
    "frame_rate_requires_review",
    "frame_rate_outside_profile",
    "color_or_geometry_requires_review",
    "audio_requires_review",
    "invalid_probe_observation",
    "input_integrity_mismatch",
    "scan_hold",
    "metadata_conflict",
}


class Pipeline:
    """Trusted local caller supplies catalogue binding, scanner, evidence policy and authority."""

    def __init__(
        self,
        queue: JobQueue,
        store: LocalObjectStore,
        processor: Processor,
        rights: RightsEngine,
        *,
        binding_allowed,
        scanner,
        evidence_allowed,
        now=lambda: datetime.now(timezone.utc),
    ):
        if not isinstance(store, LocalObjectStore):
            raise ContractError("offline media pipeline requires a local object store")
        self.queue = queue
        self.store = store
        self.processor = processor
        self.rights = rights
        self.binding_allowed = binding_allowed
        self.scanner = scanner
        self.evidence_allowed = evidence_allowed
        self.now = now

    def _decisions(self, request):
        if (
            request.asset.state is not MediaState.ACTIVE
            or not request.asset.evidence.reviewed
            or not _allowed(self.evidence_allowed, request.asset.evidence)
            or not _allowed(self.binding_allowed, request)
        ):
            return ()
        decisions = tuple(
            self.rights.decide(use, self.now()) for use in (request.analysis, request.editing)
        )
        if any(
            decision.result is not Decision.ALLOW or decision.authorization is None
            for decision in decisions
        ):
            return ()
        if decisions[0].authorization.head != decisions[1].authorization.head:
            return ()
        return decisions

    def reference(self, reference_id: str, evidence: EvidenceRef):
        """Keep an external catalogue reference as metadata, without opening it."""
        opaque_id(reference_id, "external media reference ID")
        if (
            "://" in reference_id
            or not isinstance(evidence, EvidenceRef)
            or not (evidence.reviewed and _allowed(self.evidence_allowed, evidence))
        ):
            raise ContractError(
                "external media reference requires reviewed evidence and an opaque ID"
            )
        payload = {"reference": reference_id, "evidence": asdict(evidence)}
        return self.queue.submit(canonical_digest(payload), payload, State.REFERENCE)

    def submit(self, request: Request):
        if not isinstance(request, Request):
            raise ContractError("typed media request required")
        if request.asset.object.integrity.bytes > self.processor.worker.limits.input_bytes:
            state, reason = State.HELD, "byte_quota"
        elif not self._decisions(request):
            state, reason = State.HELD, "approval_required"
        else:
            state, reason = State.QUEUED, None
        return self.queue.submit(request.id, request.to_wire(), state, reason)

    def retry_hold(self, job_id):
        row = self.queue._read(job_id)
        if row is not None and row[1] is State.HELD:
            request = Request.parse(row[0])
            if (
                request.asset.object.integrity.bytes <= self.processor.worker.limits.input_bytes
                and self._decisions(request)
            ):
                return self.queue.retry_hold(job_id)
        return self.queue.status(job_id)

    def _reap_stages(self, now):
        for (token,) in self.queue.orphaned_stages(now):
            if not isinstance(token, str) or re.fullmatch(r"[a-f0-9]{32}", token) is None:
                continue
            directory = self.queue.directory / f"quarantine-{token}"
            try:
                rmtree(directory)
            except FileNotFoundError:
                pass
            except OSError:
                continue
            self.queue.forget_stage(token)

    @contextmanager
    def _stage(self, lease):
        directory = self.queue.directory / f"quarantine-{lease.token}"
        directory.mkdir(mode=0o700)
        try:
            yield directory
        finally:
            try:
                rmtree(directory)
            except FileNotFoundError:
                pass
            self.queue.forget_stage(lease.token)

    def run_next(self, *, cancelled=lambda: False):
        limits = self.processor.worker.limits

        def epoch():
            return self.now().timestamp()

        self._reap_stages(epoch())
        lease = self.queue.lease(epoch, limits.wall_seconds + 20)
        if lease is None:
            return None
        state = State.QUARANTINE
        request = Request.parse(lease.payload)
        decisions = self._decisions(request)
        deadline = monotonic() + limits.wall_seconds
        review_record = None

        def stop():
            if not self.queue.active(lease, epoch()):
                return "lease_lost"
            if _allowed(cancelled):
                return "cancelled"
            if monotonic() >= deadline:
                return "job_timeout"
            if not decisions or not (
                _allowed(self.binding_allowed, request)
                and _allowed(self.evidence_allowed, request.asset.evidence)
                and all(
                    self.rights.revalidate(decision.authorization, self.now())
                    for decision in decisions
                )
            ):
                return "rights_changed"
            return None

        def advance(next_state, *, reason=None, result=None):
            nonlocal state
            if not self.queue.advance(
                lease, state, next_state, epoch, reason=reason, result=result
            ):
                raise ProcessingError("lease_lost")
            state = next_state

        try:
            check_stop(stop)
            expected = request.asset.object.integrity
            if expected.bytes > limits.input_bytes:
                raise ProcessingError("byte_quota")
            with self._stage(lease) as local:
                incoming = local / "source.bytes"
                with self.store.open(request.asset.object) as source, incoming.open("xb") as staged:
                    copy_verified(_GuardedReader(source, stop), expected, staged)
                check_stop(stop)
                with incoming.open("rb") as staged:
                    if not _allowed(self.scanner, staged, request):
                        raise ProcessingError("scan_hold")
                    check_stop(stop)
                    advance(State.VALIDATING)
                    observed = self.processor.probe(staged, expected, request.container, stop)
                    if request.asset.format is not None:
                        comparison = reconcile(
                            request.asset.format, request.asset.evidence, observed
                        )
                        if comparison.conflicts:
                            review_record = {
                                "schema_version": "1",
                                "job_id": lease.id,
                                "declaration": asdict(comparison.declaration),
                                "measurement": comparison.measurement.to_wire(),
                                "conflicts": [
                                    asdict(conflict) for conflict in comparison.conflicts
                                ],
                            }
                            raise ProcessingError("metadata_conflict")
                    plan(observed, request.recipe, limits)
                    check_stop(stop)
                    advance(State.PROCESSING)
                    with (local / "derivative.bytes").open("x+b") as output:
                        outcome = self.processor.render(
                            staged,
                            output,
                            observed,
                            request.container,
                            request.recipe,
                            stop,
                            on_verify=lambda: advance(State.VERIFYING),
                        )
                        check_stop(stop)
                        derivative = ObjectRef(
                            request.asset.object.scope, StorageClass.WORKING, outcome.output.asset
                        )
                        receipt = {
                            "schema_version": "1",
                            "job_id": lease.id,
                            "input_asset_id": request.asset.asset_id,
                            "source_evidence": {
                                "evidence_id": request.asset.evidence.evidence_id,
                                "source_revision": request.asset.evidence.source_revision,
                            },
                            "output": asdict(derivative),
                            "processing": outcome.to_wire(),
                            "agreement_revision": request.analysis.agreement_revision,
                            "rights_citations": [
                                asdict(citation)
                                for citation in sorted(
                                    {
                                        citation
                                        for decision in decisions
                                        for citation in decision.citations
                                    }
                                )
                            ],
                            "policy_head": asdict(decisions[0].authorization.head),
                        }
                        self.store.put(derivative, _GuardedReader(output, stop))
            check_stop(stop)
            advance(State.READY, result=receipt)
        except (ProcessingError, IntegrityError, OSError, ContractError) as error:
            reason = (
                error.code
                if isinstance(error, ProcessingError)
                else (
                    "input_integrity_mismatch"
                    if isinstance(error, IntegrityError)
                    else "processing_infrastructure_failed"
                )
            )
            if reason == "lease_lost":
                return self.queue.status(lease.id)
            if reason == "rights_changed":
                terminal = State.REVOKED
            elif reason == "cancelled":
                terminal = State.CANCELLED
            else:
                terminal = State.HELD if reason in _REVIEWABLE else State.FAILED
            self.queue.advance(lease, state, terminal, epoch, reason=reason, result=review_record)
        return self.queue.status(lease.id)

    def review(self, job_id):
        row = self.queue._read(job_id)
        if (
            row is not None
            and row[1] is State.HELD
            and row[2] is not None
            and self._decisions(Request.parse(row[0]))
        ):
            return row[2]
        return None

    def receipt(self, job_id):
        row = self.queue._read(job_id)
        if row is None or row[1] is not State.READY:
            return None
        request = Request.parse(row[0])
        if not self._decisions(request):
            self.queue.withdraw_result(job_id)
            return None
        body = row[2]
        reference = parse_object(body["output"])
        try:
            with self.store.open(reference) as output:
                copy_verified(output, reference.integrity)
        except (OSError, IntegrityError):
            self.queue.fail_result(job_id)
            return None
        if not self._decisions(request):
            self.queue.withdraw_result(job_id)
            return None
        if self.queue.status(job_id).state is not State.READY:
            return None
        return body

    @contextmanager
    def open_derivative(self, job_id):
        """Return a bounded private reader that rechecks rights on each read."""
        ready = self.receipt(job_id)
        if ready is None:
            raise PermissionError("no eligible derivative")
        request = Request.parse(self.queue._read(job_id)[0])
        reference = parse_object(ready["output"])

        def stop():
            if self.queue.status(job_id).state is State.READY and self._decisions(request):
                return None
            self.queue.withdraw_result(job_id)
            return "rights_changed"

        with self.store.open(reference) as output:
            guarded = _GuardedReader(output, stop)
            copy_verified(guarded, reference.integrity)
            output.seek(0)
            yield guarded
