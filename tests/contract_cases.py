import json
from pathlib import Path

from vjstv.contracts import EvidenceRef, GrantDecision, ModelRequest, ModelResult, Trace


PARSERS = {
    "evidence-ref": EvidenceRef.parse,
    "grant-decision": GrantDecision.parse,
    "model-request": ModelRequest.parse,
    "model-result": ModelResult.parse,
    "trace": Trace.parse,
}


def cases():
    fixtures = json.loads((Path(__file__).parent / "fixtures" / "contracts_v1.json").read_text())
    for kind, body in fixtures.items():
        yield kind, body, True
        yield kind, {**body, "schema_version": "2"}, False
        yield kind, {**body, "private_contact": "synthetic"}, False
        yield kind, [body], False

    evidence = fixtures["evidence-ref"]
    yield "evidence-ref", {**evidence, "classification": "PRIVATE", "reviewed": False}, True
    yield "evidence-ref", {**evidence, "evidence_id": "fixture\n"}, False
    yield "evidence-ref", {**evidence, "reviewed": 1}, False
    yield "evidence-ref", {k: v for k, v in evidence.items() if k != "source_revision"}, False
    yield "grant-decision", {**fixtures["grant-decision"], "reason": 14}, False
    request = fixtures["model-request"]
    yield "model-request", {**request, "purpose": "production_restart"}, False
    yield "model-request", {**request, "evidence_ids": ["fixture:playback"] * 17}, False
    result = fixtures["model-result"]
    yield "model-result", {**result, "citations": []}, False
    yield "model-result", {**result, "abstained": True}, False
    yield "model-result", {**result, "abstained": True, "citations": []}, True
    trace = fixtures["trace"]
    yield "trace", {**trace, "outcome": "evidence_denied", "sources": []}, True
    yield "trace", {**trace, "outcome": "evidence_denied"}, False
    yield "trace", {**trace, "sources": [{"evidence_id": "fixture:playback"}]}, False
