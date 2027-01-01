"""Bounded local inference broker client; no hosted fallback or tool execution."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import socket
from threading import BoundedSemaphore
from time import monotonic
from typing import Callable, Protocol

from .contracts import EvidenceRef, ModelRequest, ModelResult, Visibility
from .index import EvidenceLookup
from .inference.socket_io import Cancelled, read_frame, write_frame

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_MAX_RESPONSE = 16384


class Transport(Protocol):
    def exchange(self, payload: bytes, deadline: float) -> bytes: ...


class UnixTransport:
    """Length-prefixed JSON over an operator-provisioned, isolated Unix socket."""

    def __init__(self, path: str):
        if not isinstance(path, str) or not path.startswith("/") or "\x00" in path:
            raise ValueError("absolute local socket path required")
        self.path = path

    def exchange(self, payload: bytes, deadline: float, *, cancelled=None, max_response=_MAX_RESPONSE) -> bytes:
        if cancelled is not None and cancelled():
            raise Cancelled()
        left = deadline - monotonic()
        if left <= 0:
            raise TimeoutError("deadline exceeded")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(left)
            conn.connect(self.path)
            try:
                write_frame(conn, payload, deadline, cancelled)
            except BrokenPipeError:
                # A saturated broker may send its refusal before reading any input.
                pass
            return read_frame(conn, deadline, max_response, cancelled)


@dataclass(frozen=True)
class InferencePolicy:
    model_digest: str
    timeout_seconds: float = 5
    max_input_bytes: int = 32000
    max_output_tokens: int = 256

    def __post_init__(self):
        if not isinstance(self.model_digest, str) or not _DIGEST.fullmatch(self.model_digest):
            raise ValueError("approved SHA-256 digest required")
        if type(self.timeout_seconds) not in (int, float) or not 0 < self.timeout_seconds <= 60:
            raise ValueError("invalid timeout")
        if type(self.max_input_bytes) is not int or not 256 <= self.max_input_bytes <= 131072:
            raise ValueError("invalid input budget")
        if type(self.max_output_tokens) is not int or not 1 <= self.max_output_tokens <= 2048:
            raise ValueError("invalid output budget")


@dataclass(frozen=True)
class InferenceReceipt:
    result: ModelResult
    model_digest: str
    stop_reason: str
    input_bytes: int = 0


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


class LocalInferenceGateway:
    """An extractive first stage: model can select, but cannot invent, quotations."""

    def __init__(self, index: EvidenceLookup, transport: Transport, policy: InferencePolicy,
                 allowed: Callable[[EvidenceRef, str], bool],
                 enabled: Callable[[], bool] = lambda: False, *,
                 admitted_purposes: tuple[str, ...] | None = None):
        self.index, self.transport, self.policy = index, transport, policy
        self.allowed, self.enabled = allowed, enabled
        self.slot = BoundedSemaphore(1)
        self.admitted_purposes = admitted_purposes

    def answer(self, request: ModelRequest, *, cancelled=None) -> InferenceReceipt:
        def stop(reason, size=0):
            return InferenceReceipt(
                ModelResult(request.trace_id, "Insufficient qualified evidence; no answer.", (), True,
                            "local-extractive"), self.policy.model_digest, reason, size)

        if not self.slot.acquire(blocking=False):
            return stop("queue_saturated")
        size = 0
        interruption = None
        try:
            if self.enabled() is not True:
                return stop("disabled")
            if self.admitted_purposes is not None and request.purpose not in self.admitted_purposes:
                return stop("purpose_denied")
            if cancelled is not None and cancelled():
                return stop("cancelled")
            deadline = monotonic() + self.policy.timeout_seconds
            if not request.evidence_ids or len(set(request.evidence_ids)) != len(request.evidence_ids):
                return stop("evidence_denied")
            entries = {}
            for key in request.evidence_ids:
                entry = self.index.lookup(key)
                if entry is None:
                    return stop("evidence_denied")
                ref, content = entry
                if (ref.classification is not Visibility.PUBLIC or not ref.reviewed
                        or self.allowed(ref, request.purpose) is not True):
                    return stop("evidence_denied")
                entries[key] = entry
            def current():
                return all(self.index.lookup(key) == entry and self.allowed(entry[0], request.purpose) is True
                           for key, entry in entries.items())

            def stop_if_changed():
                # Unix socket framing calls this before sending bytes and while waiting for the worker.
                nonlocal interruption
                if cancelled is not None and cancelled():
                    interruption = "cancelled"
                elif self.enabled() is not True:
                    interruption = "disabled"
                elif not current():
                    interruption = "evidence_changed"
                return interruption is not None

            payload = json.dumps({
                "schema_version": "1", "model_digest": self.policy.model_digest,
                "task": request.task, "purpose": request.purpose,
                "max_output_tokens": self.policy.max_output_tokens,
                "evidence": [{"id": ref.evidence_id, "revision": ref.source_revision, "text": content}
                             for ref, content in entries.values()],
            }, ensure_ascii=False).encode("utf-8")
            size = len(payload)
            if size > self.policy.max_input_bytes:
                return stop("input_budget", size)
            if monotonic() >= deadline:
                return stop("timeout", size)
            if stop_if_changed():
                return stop(interruption, size)
            if isinstance(self.transport, UnixTransport):
                raw = self.transport.exchange(payload, deadline, cancelled=stop_if_changed)
            else:
                if cancelled is not None:
                    return stop("cancellation_unavailable", size)
                raw = self.transport.exchange(payload, deadline)
            if monotonic() >= deadline:
                return stop("timeout", size)
            if stop_if_changed():
                return stop(interruption, size)
            if not isinstance(raw, bytes) or len(raw) > _MAX_RESPONSE:
                return stop("invalid_output", size)
            out = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
            if (isinstance(out, dict) and set(out) == {"schema_version", "status"}
                    and out["schema_version"] == "2"):
                from .inference.broker import STOP_REASONS
                return stop(out["status"] if out["status"] in STOP_REASONS else "invalid_output", size)
            if (not isinstance(out, dict) or set(out) != {"model_digest", "claims"}
                    or out["model_digest"] != self.policy.model_digest):
                return stop("invalid_output", size)
            claims = out["claims"]
            if not isinstance(claims, list) or not 1 <= len(claims) <= 8:
                return stop("invalid_output", size)
            citations, quotes = [], []
            for claim in claims:
                if not isinstance(claim, dict) or set(claim) != {"id", "revision", "quote"}:
                    return stop("invalid_output", size)
                key, quote = claim["id"], claim["quote"]
                if not isinstance(key, str) or key not in entries or not isinstance(quote, str):
                    return stop("invalid_output", size)
                ref, content = entries[key]
                if (claim["revision"] != ref.source_revision or not quote.strip()
                        or len(quote) > 1000 or quote not in content):
                    return stop("invalid_output", size)
                citations.append(key)
                quotes.append(quote)
            # A source change while inference was running invalidates the response.
            if stop_if_changed():
                return stop(interruption, size)
            if monotonic() >= deadline:
                return stop("timeout", size)
            return InferenceReceipt(
                ModelResult(request.trace_id, "\n".join(quotes), tuple(dict.fromkeys(citations)), False,
                            "local-extractive"), self.policy.model_digest, "completed", size)
        except Cancelled:
            return stop(interruption or "cancelled", size)
        except TimeoutError:
            return stop("timeout", size)
        except Exception:  # Fail closed at the injected policy/transport boundary.
            return stop("invalid_or_unavailable", size)
        finally:
            self.slot.release()
