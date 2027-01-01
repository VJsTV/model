"""Offline route trust contract for the product API's synthetic request shapes."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

from .contracts import ContractError, opaque_id

_MAX_AUTH_AGE = timedelta(minutes=5)


class Authentication(StrEnum):
    PUBLIC = "public"
    BROWSER_CHALLENGE = "browser_challenge"
    OPERATOR = "operator"
    CONFIRMATION = "confirmation"
    PAYMENT_PROVIDER = "payment_provider"
    SCHEDULER = "scheduler"


class OriginPolicy(StrEnum):
    NONE = "none"
    REQUIRED = "required"
    MACHINE_ONLY = "machine_only"


class Intent(StrEnum):
    HEALTH = "health"
    REVIEW_CASE = "review_case"
    ANALYTICS = "analytics"
    ANALYTICS_CHARTS = "analytics_charts"
    SUBSCRIPTION_DRAFT = "subscription_draft"
    CONFIRM_SUBSCRIPTION = "confirm_subscription"
    CHECKOUT_DRAFT = "checkout_draft"
    PAYMENT_CALLBACK = "payment_callback"
    STREAM_STATUS = "stream_status"
    STREAM_HEARTBEAT = "stream_heartbeat"
    PREFLIGHT = "preflight"


class Moderation(StrEnum):
    CLEAR = "clear"
    FLAGGED = "flagged"
    UNAVAILABLE = "unavailable"


class PaymentKind(StrEnum):
    PAID = "paid"
    REFUNDED = "refunded"
    DISPUTED = "disputed"


FieldSpec = tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class RouteRule:
    authentication: Authentication
    origin: OriginPolicy
    intent: Intent
    quota: str | None
    max_body: int = 0
    body: FieldSpec = ()
    query: FieldSpec = ()
    moderation: bool = False


_PUBLIC = Authentication.PUBLIC
_MACHINE = OriginPolicy.MACHINE_ONLY
_BROWSER = OriginPolicy.REQUIRED
_ANY_ORIGIN = OriginPolicy.NONE
_PREFLIGHT = RouteRule(_PUBLIC, _BROWSER, Intent.PREFLIGHT, None)
_ROUTES = {
    ("GET", "/api/health"): RouteRule(_PUBLIC, _ANY_ORIGIN, Intent.HEALTH, "public-read"),
    ("GET", "/api/analytics"): RouteRule(Authentication.OPERATOR, _ANY_ORIGIN, Intent.ANALYTICS, "analytics"),
    ("GET", "/api/analytics/charts"): RouteRule(Authentication.OPERATOR, _ANY_ORIGIN, Intent.ANALYTICS_CHARTS, "analytics"),
    ("POST", "/api/subscribe"): RouteRule(Authentication.BROWSER_CHALLENGE, _BROWSER, Intent.SUBSCRIPTION_DRAFT,
                                           "subscription", 2048, (("subscription_id", "id"),)),
    ("GET", "/api/subscribe/confirm"): RouteRule(Authentication.CONFIRMATION, _ANY_ORIGIN, Intent.CONFIRM_SUBSCRIPTION,
                                                 "subscription", query=(("confirmation_id", "id"),)),
    ("OPTIONS", "/api/checkout/create-session"): _PREFLIGHT,
    ("POST", "/api/checkout/create-session"): RouteRule(Authentication.BROWSER_CHALLENGE, _BROWSER,
                                                        Intent.CHECKOUT_DRAFT, "checkout", 2048, (("product_id", "id"),)),
    ("POST", "/api/checkout/webhook"): RouteRule(Authentication.PAYMENT_PROVIDER, _MACHINE,
                                                Intent.PAYMENT_CALLBACK, "provider", 8192, (
        ("schema_version", "version"), ("event_id", "id"), ("order_id", "id"), ("kind", "payment"),
        ("product_id", "id"),
        ("license_revision", "id"), ("amount_minor", "amount"), ("currency", "currency"),
    )),
    ("GET", "/api/stream/status"): RouteRule(_PUBLIC, _ANY_ORIGIN, Intent.STREAM_STATUS, "public-read"),
    ("OPTIONS", "/api/stream/status"): _PREFLIGHT,
    ("POST", "/api/stream/heartbeat"): RouteRule(Authentication.SCHEDULER, _MACHINE, Intent.STREAM_HEARTBEAT,
                                                 "scheduler", 2048, (("channel_id", "id"), ("sequence", "sequence"))),
}
for _path, _field in (("submit", "submission_id"), ("booking", "request_id"),
                      ("partner", "request_id"), ("report", "report_id")):
    _ROUTES["POST", f"/api/{_path}"] = RouteRule(
        Authentication.BROWSER_CHALLENGE, _BROWSER, Intent.REVIEW_CASE, "intake", 4096,
        ((_field, "id"), ("statement", "statement")), moderation=True,
    )


def route_matrix() -> tuple[tuple[str, str, RouteRule], ...]:
    return tuple((method, path, rule) for (method, path), rule in sorted(_ROUTES.items()))


@dataclass(frozen=True, slots=True)
class ApiRequest:
    method: str
    path: str
    raw_body: bytes = b""
    origin: str | None = None
    content_type: str | None = None
    query: tuple[tuple[str, str], ...] = ()

    def fingerprint(self) -> str:
        frame = json.dumps((self.method, self.path, self.origin, self.content_type, self.query),
                           ensure_ascii=True, separators=(",", ":")).encode()
        return sha256(frame + b"\n" + self.raw_body).hexdigest()


def require_api_instant(value: datetime) -> None:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ContractError("timezone-aware API time required")


@dataclass(frozen=True, slots=True)
class AuthenticatedRequest:
    """Claims from a trusted challenge, identity or provider-signature verifier."""

    authentication: Authentication
    principal: str
    audience: str
    request_fingerprint: str
    issued_at: datetime
    expires_at: datetime
    resource_id: str | None = None

    def __post_init__(self) -> None:
        opaque_id(self.principal, "API principal")
        opaque_id(self.audience, "API audience")
        require_api_instant(self.issued_at)
        require_api_instant(self.expires_at)
        if (not isinstance(self.authentication, Authentication) or self.authentication is Authentication.PUBLIC
                or not isinstance(self.request_fingerprint, str)
                or not re.fullmatch(r"[a-f0-9]{64}", self.request_fingerprint)
                or not timedelta(0) < self.expires_at - self.issued_at <= _MAX_AUTH_AGE):
            raise ContractError("invalid authenticated request receipt")
        if self.authentication in {Authentication.CONFIRMATION, Authentication.SCHEDULER}:
            opaque_id(self.resource_id, "authenticated resource")
        elif self.resource_id is not None:
            raise ContractError("unexpected authenticated resource")


@dataclass(frozen=True, slots=True)
class ApiAdmission:
    intent: Intent
    principal: str
    fingerprint: str
    fields: tuple[tuple[str, str | int], ...]


@dataclass(frozen=True, slots=True)
class ApiDecision:
    status: int
    code: str
    admission: ApiAdmission | None = None

    def audit_summary(self) -> dict:
        return {"schema_version": "1", "status": self.status, "code": self.code}


def _unique_object(pairs: list[tuple]) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate field")
        obj[key] = value
    return obj


def _valid(kind: str, value: object) -> bool:
    if kind == "version":
        return value == "1"
    if kind == "id":
        try:
            opaque_id(value, "request field")
        except ContractError:
            return False
        return True
    if kind == "statement":
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 2000:
            return False
        try:
            value.encode("utf-8")
        except UnicodeError:
            return False
        return all(ord(char) >= 32 or char in "\t\r\n" for char in value)
    if kind == "payment":
        return isinstance(value, str) and value in {member.value for member in PaymentKind}
    if kind == "amount":
        return type(value) is int and 1 <= value <= 100_000_000
    if kind == "currency":
        return isinstance(value, str) and re.fullmatch(r"[A-Z]{3}", value) is not None
    return kind == "sequence" and type(value) is int and 1 <= value < 2**53


def _shape(fields: object, spec: FieldSpec) -> bool:
    return isinstance(fields, dict) and fields.keys() == {name for name, _ in spec} and all(
        _valid(kind, fields[name]) for name, kind in spec
    )


class ApiGate:
    """Validates requests and issues only local simulation intents."""

    def __init__(self, *, origins: frozenset[str], audience: str,
                 authenticate: Callable[[Authentication, ApiRequest, datetime], AuthenticatedRequest | None],
                 quota: Callable[[str, str, datetime], bool | None],
                 moderate: Callable[[ApiRequest, dict], Moderation] | None = None,
                 proof_current: Callable[[AuthenticatedRequest], bool] | None = None):
        for origin in origins:
            try:
                url = urlsplit(origin)
                if (url.scheme != "https" or not url.hostname or "*" in origin or url.username is not None
                        or url.password is not None or url.path or url.query or url.fragment
                        or origin != f"https://{url.netloc}"):
                    raise ValueError
            except (TypeError, ValueError):
                raise ContractError("invalid configured browser origin") from None
        self._origins = frozenset(origins)
        self._audience = opaque_id(audience, "API audience")
        self._authenticate = authenticate
        self._quota = quota
        self._moderate = moderate
        self._proof_current = proof_current

    def _proof_error(self, proof: AuthenticatedRequest | None) -> ApiDecision | None:
        if proof is not None and self._proof_current is not None:
            try:
                current = self._proof_current(proof)
            except Exception:
                current = None
            if current is False:
                return ApiDecision(401, "authentication_denied")
            if current is not True:
                return ApiDecision(503, "authentication_unavailable")
        return None

    def authorize(self, request: ApiRequest, now: datetime) -> ApiDecision:
        require_api_instant(now)
        if (not isinstance(request, ApiRequest) or not isinstance(request.method, str)
                or not isinstance(request.path, str) or len(request.path) > 160
                or not isinstance(request.raw_body, bytes)
                or (request.origin is not None and (not isinstance(request.origin, str) or len(request.origin) > 512))
                or (request.content_type is not None
                    and (not isinstance(request.content_type, str) or len(request.content_type) > 128))):
            return ApiDecision(400, "invalid_request")
        rule = _ROUTES.get((request.method, request.path))
        if rule is None:
            if any(path == request.path for _, path in _ROUTES):
                return ApiDecision(405, "method_denied")
            return ApiDecision(404, "unknown_route")
        if (rule.origin is OriginPolicy.REQUIRED and request.origin not in self._origins
                or rule.origin is OriginPolicy.MACHINE_ONLY and request.origin is not None):
            return ApiDecision(403, "origin_denied")
        if len(request.raw_body) > rule.max_body:
            return ApiDecision(413, "body_too_large")
        if rule.body and request.content_type not in ("application/json", "application/json; charset=utf-8"):
            return ApiDecision(415, "content_type_denied")
        if (not isinstance(request.query, tuple) or len(request.query) != len(rule.query)
                or not all(isinstance(pair, tuple) and len(pair) == 2 and isinstance(pair[0], str)
                           for pair in request.query)):
            return ApiDecision(400, "invalid_query")
        query = dict(request.query)
        if not _shape(query, rule.query):
            return ApiDecision(400, "invalid_query")

        fingerprint = request.fingerprint()
        principal = "anonymous"
        proof = None
        if rule.authentication is not Authentication.PUBLIC:
            try:
                proof = self._authenticate(rule.authentication, request, now)
            except Exception:
                return ApiDecision(503, "authentication_unavailable")
            if (not isinstance(proof, AuthenticatedRequest) or proof.authentication is not rule.authentication
                    or proof.audience != self._audience or proof.request_fingerprint != fingerprint
                    or not proof.issued_at <= now < proof.expires_at):
                return ApiDecision(401, "authentication_denied")
            principal = proof.principal
            if error := self._proof_error(proof):
                return error

        if rule.quota is not None:
            try:
                limited = self._quota(rule.quota, principal, now)
            except Exception:
                limited = None
            if limited is not True:
                return ApiDecision(429, "quota_exceeded") if limited is False else ApiDecision(503, "quota_unavailable")
        body = {}
        if rule.body:
            try:
                body = json.loads(request.raw_body.decode("utf-8"), object_pairs_hook=_unique_object)
            except (ValueError, RecursionError):
                return ApiDecision(400, "invalid_body")
            if not _shape(body, rule.body):
                return ApiDecision(400, "invalid_body")
        if proof is not None:
            if (rule.authentication is Authentication.SCHEDULER and proof.resource_id != body["channel_id"]
                    or rule.authentication is Authentication.CONFIRMATION and proof.resource_id != query["confirmation_id"]):
                return ApiDecision(403, "resource_denied")
        if error := self._proof_error(proof):
            return error
        admission = ApiAdmission(rule.intent, principal, fingerprint, tuple(sorted({**query, **body}.items())))
        if rule.moderation:
            try:
                finding = self._moderate(request, body) if self._moderate is not None else Moderation.UNAVAILABLE
            except Exception:
                finding = Moderation.UNAVAILABLE
            if error := self._proof_error(proof):
                return error
            if finding is Moderation.CLEAR:
                code = "review_required"
            elif finding is Moderation.FLAGGED:
                code = "review_flagged"
            else:
                code = "moderation_unavailable"
            return ApiDecision(202, code, admission)
        if rule.intent is Intent.PREFLIGHT:
            return ApiDecision(204, "preflight_allowed")
        return ApiDecision(200 if request.method == "GET" else 202, "accepted", admission)
