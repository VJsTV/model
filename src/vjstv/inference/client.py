"""Capability routing and validation for owner-admitted local inference drafts."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import stat
from time import monotonic

from ..local_inference import UnixTransport
from .broker import STOP_REASONS, private_socket_dir, validate_metrics
from .manifest import Manifest, canonical, object_fields
from .socket_io import Cancelled
from .wire import MAX_REQUEST, MAX_RESPONSE, Request, decode, validate_result


@dataclass(frozen=True, slots=True)
class Route:
    manifest: Manifest
    socket_path: Path
    capability: str
    purpose: str

    def __post_init__(self):
        if (self.capability not in self.manifest.capabilities or self.purpose not in self.manifest.purposes
                or not self.socket_path.is_absolute()):
            raise ValueError("route is outside the approved profile")


def _transport(path):
    if not private_socket_dir(path):
        raise PermissionError("socket requires a private owner-only directory")
    details = path.lstat()
    if (not stat.S_ISSOCK(details.st_mode) or details.st_uid != os.getuid() or details.st_mode & 0o077):
        raise PermissionError("socket must belong to this operator")
    return UnixTransport(str(path))


def health(path: Path, timeout: float = 2):
    deadline = monotonic() + timeout
    raw = _transport(path).exchange(canonical({"schema_version": "2", "op": "health"}), deadline)
    return decode(raw, MAX_RESPONSE)


class Router:
    def __init__(self, routes: tuple[Route, ...], *, admitted, enabled):
        self.routes = {(route.capability, route.purpose): route for route in routes}
        if len(self.routes) != len(routes):
            raise ValueError("ambiguous local capability route")
        self.admitted = admitted
        self.enabled = enabled

    def infer(self, raw, *, cancelled=None):
        """Return a validated draft or an abstention. Proposals stay inert data."""
        def stop(reason):
            return {"schema_version": "2", "status": reason, "abstained": True}

        try:
            request = Request.parse(raw)
        except (ValueError, KeyError, TypeError, RecursionError):
            return stop("invalid_input")
        try:
            if self.enabled() is not True:
                return stop("disabled")
            if cancelled is not None and cancelled():
                return stop("cancelled")
            route = self.routes.get((request.capability, request.purpose))
            if route is None:
                return stop("capability_unavailable")
            if route.manifest.digest != request.model_digest:
                return stop("model_unavailable")
            if self.admitted(request) is not True:
                return stop("purpose_denied")
            payload = canonical(request.to_wire())
            if len(payload) > MAX_REQUEST:
                return stop("input_budget")
            deadline = monotonic() + request.timeout_ms / 1000
            reply = decode(_transport(route.socket_path).exchange(payload, deadline, cancelled=cancelled,
                                                               max_response=MAX_RESPONSE), MAX_RESPONSE)
            if reply.get("schema_version") != "2":
                return stop("invalid_output")
            if reply.get("status") in STOP_REASONS and reply.keys() == {"schema_version", "status"}:
                return stop(reply["status"])
            object_fields(reply, "schema_version status model_digest trace_id output metrics")
            if (reply["status"] != "completed" or reply["model_digest"] != route.manifest.digest
                    or reply["trace_id"] != request.trace_id):
                return stop("invalid_output")
            value = reply["output"]
            if request.functions or request.output_schema is not None:
                value = canonical(value).decode()
            validate_result(request, value)
            validate_metrics(reply["metrics"], request.output_tokens)
            if self.enabled() is not True or self.admitted(request) is not True:
                return stop("purpose_denied")
            if cancelled is not None and cancelled():
                return stop("cancelled")
            if monotonic() >= deadline:
                return stop("timeout")
            return {**reply, "abstained": False}
        except Cancelled:
            return stop("cancelled")
        except TimeoutError:
            return stop("timeout")
        except OSError:
            return stop("model_unavailable")
        except Exception:
            return stop("invalid_output")
