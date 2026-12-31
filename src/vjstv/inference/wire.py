"""Bounded JSON and typed inference and proposal contracts."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
import base64
import binascii
import json

from ..contracts import opaque_id
from .manifest import CAPABILITIES, number, object_fields

MAX_REQUEST = 384 * 1024
MAX_RESPONSE = 128 * 1024
MAX_MEDIA = 192 * 1024


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _invalid_constant(_):
    raise ValueError("non-finite JSON value")


def decode(payload: bytes, limit: int):
    if not isinstance(payload, bytes) or not 0 < len(payload) <= limit:
        raise ValueError("invalid JSON payload size")
    return json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_pairs,
                      parse_constant=_invalid_constant)


def text(value, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\0" in value:
        raise ValueError("invalid text")
    value.encode("utf-8")
    return value


def shape(raw):
    if not isinstance(raw, dict) or len(raw) > 24:
        raise ValueError("invalid object schema")
    for key, value in raw.items():
        opaque_id(key, "object field")
        if value not in ("string", "integer", "number", "boolean"):
            raise ValueError("unsupported object field type")
    return raw


def check_object(value, expected):
    if not isinstance(value, dict) or value.keys() != expected.keys():
        raise ValueError("object schema fields do not match")
    for key, kind in expected.items():
        item = value[key]
        if kind == "string":
            text(item, 2048)
        elif kind == "integer":
            number(item, -(2**53 - 1), 2**53 - 1)
        elif kind == "number":
            if type(item) not in (int, float) or not -1e15 <= item <= 1e15 or not isfinite(item):
                raise ValueError("invalid number field")
        elif type(item) is not bool:
            raise ValueError("invalid boolean field")


@dataclass(frozen=True, slots=True)
class Request:
    trace_id: str
    model_digest: str
    capability: str
    purpose: str
    prompt: str
    output_tokens: int
    timeout_ms: int
    media: dict | None
    output_schema: dict | None
    functions: dict

    @classmethod
    def parse(cls, raw):
        object_fields(raw, "schema_version op classification trace_id model_digest capability purpose prompt output_tokens timeout_ms media output_schema functions")
        if raw["schema_version"] != "2" or raw["op"] != "infer" or raw["classification"] != "PUBLIC":
            raise ValueError("unsupported inference request")
        for field in ("trace_id", "model_digest", "purpose"):
            opaque_id(raw[field], field)
        capability = raw["capability"]
        if not isinstance(capability, str) or capability not in CAPABILITIES:
            raise ValueError("unknown inference capability")
        text(raw["prompt"], 120000)
        number(raw["output_tokens"], 1, 2048)
        number(raw["timeout_ms"], 1, 60000)
        media = raw["media"]
        if capability in {"vision", "speech", "audio_embedding"}:
            object_fields(media, "mime data")
            offered = {"image/png", "image/jpeg"} if capability == "vision" else {"audio/wav"}
            if media["mime"] not in offered:
                raise ValueError("unsupported media MIME type")
            media_bytes(media)
        elif media is not None:
            raise ValueError("media does not match capability")
        if raw["output_schema"] is not None:
            shape(raw["output_schema"])
        functions = raw["functions"]
        if not isinstance(functions, dict) or len(functions) > 8:
            raise ValueError("invalid function proposal allowlist")
        for name, arguments in functions.items():
            opaque_id(name, "function proposal")
            shape(arguments)
        if capability in {"speech", "embedding", "audio_embedding", "rerank"} and (
                functions or raw["output_schema"] is not None):
            raise ValueError("this capability has a fixed result shape")
        if capability == "rerank":
            rerank_pair(raw["prompt"])
        return cls(**{name: raw[name] for name in cls.__dataclass_fields__})

    def to_wire(self):
        return {"schema_version": "2", "op": "infer", "classification": "PUBLIC",
                **{name: getattr(self, name) for name in self.__dataclass_fields__}}

    def structured_schema(self):
        if self.output_schema is None and not self.functions:
            return None

        def properties(fields):
            return {"type": "object", "properties": {k: {"type": v} for k, v in fields.items()},
                    "required": sorted(fields), "additionalProperties": False}

        calls = {"type": "array", "maxItems": 8}
        if self.functions:
            calls["items"] = {"anyOf": [
                {"type": "object", "properties": {"name": {"const": name},
                                                  "arguments": properties(arguments)},
                 "required": ["name", "arguments"], "additionalProperties": False}
                for name, arguments in sorted(self.functions.items())
            ]}
        else:
            calls["maxItems"] = 0
            calls["items"] = {"type": "object"}
        output = {"type": "string"} if self.output_schema is None else properties(self.output_schema)
        return {"type": "object", "properties": {"output": output, "calls": calls},
                "required": ["output", "calls"], "additionalProperties": False}

    def formatted_prompt(self):
        if self.output_schema is None and not self.functions:
            return self.prompt
        policy = json.dumps({"output": self.output_schema, "functions": self.functions}, sort_keys=True)
        return ("Return only a JSON object with fields output and calls. calls is an array of proposed "
                "objects with name and arguments. Use an empty array when no proposal is needed. "
                "Follow this output contract. No calls are executed.\n" + policy + "\nTask data:\n" + self.prompt)


def media_bytes(media):
    encoded = text(media["data"], 4 * ((MAX_MEDIA + 2) // 3))
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("invalid media encoding") from exc
    if not 0 < len(raw) <= MAX_MEDIA:
        raise ValueError("media exceeds admitted size")
    return raw


def rerank_pair(prompt):
    pair = object_fields(decode(prompt.encode("utf-8"), MAX_REQUEST), "query document")
    return text(pair["query"], 8192), text(pair["document"], 32768)


def validate_result(request: Request, raw):
    if request.capability == "rerank":
        if type(raw) not in (int, float) or not -1e6 <= raw <= 1e6:
            raise ValueError("invalid rerank score")
        return raw
    if request.capability in {"embedding", "audio_embedding"}:
        if (not isinstance(raw, list) or not 1 <= len(raw) <= 4096
                or any(type(v) not in (float, int) or not -1e6 <= v <= 1e6 for v in raw)):
            raise ValueError("invalid embedding vector")
        return raw
    if request.capability == "speech" and raw == "":
        return ""
    value = text(raw, 12000)
    if request.output_schema is None and not request.functions:
        return value
    structured = object_fields(decode(value.encode(), MAX_RESPONSE), "output calls")
    if request.output_schema is None:
        text(structured["output"], 8000)
    else:
        check_object(structured["output"], request.output_schema)
    calls = structured["calls"]
    if not isinstance(calls, list) or len(calls) > 8:
        raise ValueError("invalid function proposal list")
    for call in calls:
        object_fields(call, "name arguments")
        if not isinstance(call["name"], str) or call["name"] not in request.functions:
            raise ValueError("unapproved function proposal")
        check_object(call["arguments"], request.functions[call["name"]])
    return structured


def validate_claims(raw, evidence):
    claims = object_fields(raw, "claims")["claims"]
    if not isinstance(claims, list) or not 1 <= len(claims) <= 8:
        raise ValueError("invalid evidence claims")
    for claim in claims:
        object_fields(claim, "id revision quote")
        quote = text(claim["quote"], 1000)
        ref = evidence.get(opaque_id(claim["id"], "evidence ID"))
        if ref is None or claim["revision"] != ref["revision"] or quote not in ref["text"]:
            raise ValueError("unverified claim")
    return claims
