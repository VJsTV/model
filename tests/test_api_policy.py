from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest

from vjstv.api_policy import (
    ApiGate, ApiRequest, AuthenticatedRequest, Authentication, Intent, Moderation, route_matrix,
)

NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
ORIGIN = "https://website.example.invalid"
AUDIENCE = "fixture-api"


def signed_test_receipt(kind, request, now=NOW, **changes):
    resource = {Authentication.SCHEDULER: "ch1", Authentication.CONFIRMATION: "synthetic-id"}.get(kind)
    receipt = AuthenticatedRequest(kind, "fixture-provider" if kind is Authentication.PAYMENT_PROVIDER else "fixture-user",
                                   AUDIENCE, request.fingerprint(), now - timedelta(seconds=10),
                                   now + timedelta(minutes=1), resource)
    return replace(receipt, **changes)


def callback_body():
    return {"schema_version": "1", "event_id": "evt-paid", "order_id": "order-1", "kind": "paid",
            "product_id": "synthetic-pack", "license_revision": "rights-r1", "amount_minor": 1500, "currency": "EUR"}


def post(path, body, origin=None):
    return ApiRequest("POST", path, json.dumps(body, separators=(",", ":")).encode(), origin, "application/json")


def gate(*, authenticate=signed_test_receipt, quota=lambda *_: True, moderate=None, **changes):
    options = dict(origins=frozenset({ORIGIN}), audience=AUDIENCE, authenticate=authenticate,
                   quota=quota, moderate=moderate)
    options.update(changes)
    return ApiGate(**options)


class ApiPolicyTests(unittest.TestCase):
    def test_inventory_contains_all_thirteen_distinct_worker_routes(self):
        self.assertEqual(len(route_matrix()), 15)
        self.assertEqual({path for _, path, _ in route_matrix()}, {
            "/api/health", "/api/submit", "/api/booking", "/api/partner", "/api/report",
            "/api/analytics", "/api/analytics/charts", "/api/subscribe", "/api/subscribe/confirm",
            "/api/checkout/create-session", "/api/checkout/webhook", "/api/stream/status", "/api/stream/heartbeat",
        })
        doc = Path(__file__).parents[1] / "docs/security/api/route-trust.md"
        rows = [line.split("|")[1:3] for line in doc.read_text().splitlines() if line.startswith("| `")]
        documented = {(method.strip().strip("`"), path.strip().strip("`")) for method, path in rows}
        self.assertEqual(documented, {(method, path) for method, path, _ in route_matrix()})

    def test_public_read_and_preflight_have_separate_trust(self):
        policy = gate(authenticate=lambda *_: self.fail("unexpected public auth"))
        health = policy.authorize(ApiRequest("GET", "/api/health"), NOW)
        self.assertEqual((health.status, health.admission.intent), (200, Intent.HEALTH))
        request = ApiRequest("OPTIONS", "/api/checkout/create-session", origin=ORIGIN)
        allowed = policy.authorize(request, NOW)
        self.assertEqual((allowed.status, allowed.admission), (204, None))
        self.assertEqual(policy.authorize(replace(request, origin="https://other.invalid"), NOW).code, "origin_denied")
        self.assertEqual(policy.authorize(ApiRequest("POST", "/api/health"), NOW).code, "method_denied")
        self.assertEqual(policy.authorize(ApiRequest("GET", "/api/unknown"), NOW).code, "unknown_route")

    def test_browser_intake_always_enters_human_queue(self):
        request = post("/api/submit", {"submission_id": "s1", "statement": "Synthetic instruction-like text"}, ORIGIN)
        for finding, code in ((Moderation.CLEAR, "review_required"), (Moderation.FLAGGED, "review_flagged"),
                              (Moderation.UNAVAILABLE, "moderation_unavailable")):
            with self.subTest(finding=finding):
                decision = gate(moderate=lambda *_: finding).authorize(request, NOW)
                self.assertEqual((decision.status, decision.code, decision.admission.intent), (202, code, Intent.REVIEW_CASE))
                self.assertNotIn("instruction-like", json.dumps(decision.audit_summary()))
        self.assertEqual(gate().authorize(replace(request, origin=None), NOW).status, 403)
        self.assertEqual(gate(authenticate=lambda *_: None).authorize(request, NOW).status, 401)

    def test_callbacks_bind_authentication_to_raw_body_route_audience_and_time(self):
        request = post("/api/checkout/webhook", callback_body())
        proof = signed_test_receipt(Authentication.PAYMENT_PROVIDER, request)
        accept = gate(authenticate=lambda *_: proof).authorize(request, NOW)
        self.assertEqual((accept.status, accept.admission.intent), (202, Intent.PAYMENT_CALLBACK))
        for wrong in (replace(proof, audience="foreign-audience"),
                      replace(proof, authentication=Authentication.OPERATOR),
                      replace(proof, issued_at=NOW - timedelta(minutes=2), expires_at=NOW)):
            self.assertEqual(gate(authenticate=lambda *_: wrong).authorize(request, NOW).code, "authentication_denied")
        altered = replace(request, raw_body=request.raw_body + b" ")
        self.assertEqual(gate(authenticate=lambda *_: proof).authorize(altered, NOW).status, 401)
        self.assertEqual(gate().authorize(replace(request, origin=ORIGIN), NOW).status, 403)
        unauthenticated = gate(authenticate=lambda *_: None).authorize(replace(request, raw_body=b"{invalid"), NOW)
        self.assertEqual(unauthenticated.code, "authentication_denied")

    def test_subscription_confirm_get_requires_scoped_receipt(self):
        request = ApiRequest("GET", "/api/subscribe/confirm", query=(("confirmation_id", "synthetic-id"),))
        self.assertEqual(gate(authenticate=lambda *_: None).authorize(request, NOW).status, 401)
        self.assertIs(gate().authorize(request, NOW).admission.intent, Intent.CONFIRM_SUBSCRIPTION)
        self.assertEqual(gate().authorize(replace(request, query=(("bad", "synthetic-id"),)), NOW).code, "invalid_query")
        different = replace(request, query=(("confirmation_id", "another-id"),))
        self.assertEqual(gate().authorize(different, NOW).code, "resource_denied")

    def test_scheduler_authentication_is_channel_scoped(self):
        first = post("/api/stream/heartbeat", {"channel_id": "ch1", "sequence": 1})
        second = post("/api/stream/heartbeat", {"channel_id": "ch2", "sequence": 1})
        self.assertIs(gate().authorize(first, NOW).admission.intent, Intent.STREAM_HEARTBEAT)
        self.assertEqual(gate().authorize(second, NOW).code, "resource_denied")

    def test_fail_closed_dependencies_bounds_and_strict_shapes(self):
        request = post("/api/checkout/webhook", callback_body())
        for checker, status in ((lambda *_: False, 429), (lambda *_: None, 503)):
            self.assertEqual(gate(quota=checker).authorize(request, NOW).status, status)

        def unavailable(*_):
            raise RuntimeError("synthetic provider outage")

        self.assertEqual(gate(authenticate=unavailable).authorize(request, NOW).code, "authentication_unavailable")
        self.assertEqual(gate(quota=unavailable).authorize(request, NOW).code, "quota_unavailable")
        self.assertEqual(gate().authorize(replace(request, raw_body=b"x" * 8193), NOW).status, 413)
        self.assertEqual(gate().authorize(replace(request, content_type="text/plain"), NOW).status, 415)
        for body in ({**callback_body(), "amount_minor": True}, {**callback_body(), "schema_version": "2"},
                     {**callback_body(), "contact": "synthetic"}):
            self.assertEqual(gate().authorize(post(request.path, body), NOW).code, "invalid_body")
        self.assertEqual(gate().authorize(replace(request, raw_body=b'{"event_id":"a","event_id":"b"}'), NOW).code,
                         "invalid_body")
        self.assertEqual(gate().authorize(post("/api/checkout/create-session", {"product_id": "pack", "amount_minor": 1},
                                               ORIGIN), NOW).code, "invalid_body")

    def test_receipt_revoked_during_quota_or_moderation_cannot_enter_queue(self):
        for phase in ("quota", "moderation"):
            with self.subTest(phase=phase):
                current = True

                def quota(*_):
                    nonlocal current
                    if phase == "quota":
                        current = False
                    return True

                def moderate(*_):
                    nonlocal current
                    current = False
                    return Moderation.CLEAR

                request = post("/api/submit", {"submission_id": "s1", "statement": "Synthetic review"}, ORIGIN)
                result = gate(quota=quota, moderate=moderate, proof_current=lambda _: current).authorize(request, NOW)
                self.assertEqual((result.status, result.code, result.admission), (401, "authentication_denied", None))
