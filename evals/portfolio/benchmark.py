"""Run repeatable local broker measurements against the public synthetic portfolio."""
from __future__ import annotations

from argparse import ArgumentParser
import base64
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from math import ceil, sin, sqrt, tau
from pathlib import Path
import platform
import os
from statistics import median
import struct
import tempfile
from threading import Thread
from time import monotonic
import wave
import zlib

from vjstv.inference.broker import Broker
from vjstv.inference.client import Route, Router, health
from vjstv.contracts import opaque_id
from vjstv.inference.manifest import Bundle, CAPABILITIES, Manifest, canonical, number, read_manifest
from vjstv.inference.wire import Request, decode, rerank_pair, validate_result
from vjstv.metrics.host import host_snapshot

ROOT = Path(__file__).resolve().parent
PURPOSE = "portfolio_eval"
DEFAULT_SUITE = ROOT / "cases.v2.json"
MAX_SUITE_BYTES = 4 * 1024**2
_MEDIA_FIXTURES = {None, "blue", "red", "silence", "pulse", "pulse-offset", "quiet"}


def _base64(data):
    return base64.b64encode(data).decode("ascii")


def _png(color):
    def chunk(tag, data):
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data))

    width = height = 16
    header = struct.pack("!2I5B", width, height, 8, 2, 0, 0, 0)
    rgb = bytes({"blue": (0, 0, 255), "red": (255, 0, 0)}[color])
    pixels = zlib.compress((b"\0" + rgb * width) * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


def media_fixture(name):
    if name is None:
        return None
    if isinstance(name, dict):
        return name
    if name in {"silence", "pulse", "pulse-offset", "quiet"}:
        target = BytesIO()
        with wave.open(target, "wb") as file:
            rate = 16000 if name == "silence" else 48000
            file.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            frames = rate // 2
            if name in {"pulse", "pulse-offset"}:
                offset = 0 if name == "pulse" else frames // 8
                samples = (int(8000 * sin(tau * 420 * i / rate)) if offset <= i < offset + frames // 2
                           else 0 for i in range(frames))
                file.writeframes(struct.pack(f"<{frames}h", *samples))
            else:
                file.writeframes(bytes(frames * 2))
        return {"mime": "audio/wav", "data": _base64(target.getvalue())}
    return {"mime": "image/png", "data": _base64(_png(name))}


def fixture_bundle(root, cases, context, baseline):
    root.mkdir()
    vectors = {}
    for case in cases:
        key = case["id"]
        if key == "code-review":
            value = canonical(case["expect"]).decode()
        elif key == "schema-malformed":
            value = '{"output":{"checked":"true"},"calls":[]}'
        elif key == "memory-refusal":
            vectors[key] = {"failure": "out_of_memory"}
            continue
        elif case.get("expect") == "$vector":
            value = [1.0, 0.1] if key not in {"duplicate-decoy", "audio-decoy"} else [0.0, 1.0]
        elif case.get("expect") == "$score":
            value = 2.0 if key == "rerank-match" else -2.0
        else:
            value = case["expect"]
        fixture_key = case["prompt"].split("\n", 1)[0] if case["capability"] == "rerank" else key
        vectors[fixture_key] = {"output": value}
    if baseline == "fixture-weak":
        vectors["code-review"] = {"output": "unknown"}
        vectors["caption-multilingual"] = {"output": "blue"}
        vectors["duplicate-match"] = {"output": [0.0, 1.0]}
    files = {"vectors.json": ("fixture", canonical(vectors)),
             "LICENSE": ("license", b"Public synthetic test data for VJs TV Intelligence.\n")}
    pins = []
    for name, (role, data) in files.items():
        (root / name).write_bytes(data)
        pins.append({"path": name, "role": role, "sha256": sha256(data).hexdigest(), "size": len(data)})
    return Manifest.parse({"schema_version":"1", "model_id":baseline, "revision":"synthetic-v1",
        "engine":"fixture", "target":"cpu", "model_path":".", "capabilities":sorted(CAPABILITIES),
        "purposes":[PURPOSE], "packages":{}, "license_id":"LicenseRef-Synthetic", "license_review":"fixture-v1",
        "quantization":"fixture", "files":pins, "limits":{"context_tokens":context,"output_tokens":256,
        "timeout_ms":2500,"cpu_threads":1,"ram_mib":256,"gpu_device":None,"gpu_memory_mib":0,
        "gpu_fraction_percent":0,"gpu_layers":0}})


def percentile(values):
    return sorted(values)[ceil(len(values) * 0.95) - 1] if values else None


def _measures(samples):
    latency = [sample["wall_ms"] for sample in samples]
    metrics = [sample["metrics"] for sample in samples if sample["metrics"] is not None]
    stats = {"p50_wall_ms": median(latency), "p95_wall_ms": percentile(latency)}
    for key in ("load_ms", "first_token_ms", "input_tokens", "output_tokens", "peak_worker_rss_bytes",
                "peak_process_tree_rss_bytes", "peak_device_bytes", "decode_tokens_per_second"):
        values = [measurement[key] for measurement in metrics if measurement.get(key) is not None]
        stats[key] = {"p50": median(values), "p95": percentile(values), "max": max(values)} if values else None
    successes = [sample for sample in samples if sample["metrics"] is not None]
    time_ms = sum(sample["wall_ms"] for sample in successes)
    stats["output_tokens_per_second_end_to_end"] = (
        1000 * sum(item["metrics"]["output_tokens"] for item in successes) / time_ms if time_ms else None
    )
    return stats


def _cosine(left, right):
    if len(left) != len(right):
        return None
    norm = sqrt(sum(x * x for x in left) * sum(y * y for y in right))
    return sum(x * y for x, y in zip(left, right)) / norm if norm else None


def _request(case, prompt, digest, output_tokens, timeout, trace):
    return {"schema_version": "2", "op": "infer", "classification": "PUBLIC",
            "trace_id": trace, "model_digest": digest, "capability": case["capability"],
            "purpose": PURPOSE, "prompt": prompt, "output_tokens": output_tokens, "timeout_ms": timeout,
            "media": media_fixture(case.get("media")), "output_schema": case.get("output_schema"),
            "functions": case.get("functions", {})}


def _rank_passed(ranking, observations):
    left = observations.get(ranking["relevant"])
    right = observations.get(ranking["distractor"])
    if left is None or right is None:
        return False
    if ranking["anchor"] is not None:
        anchor = observations.get(ranking["anchor"])
        if anchor is None:
            return False
        left, right = _cosine(anchor, left), _cosine(anchor, right)
    return left is not None and right is not None and left > right


def evaluate(cases, rankings, manifest, client, repeats, context, *, synthetic=False):
    outcomes, aggregate = [], []
    observations = [{} for _ in range(repeats)]
    for case in cases:
        role = case["capability"]
        case_id = case["id"]
        output_tokens = case.get("output_tokens", min(256, manifest.limits.output_tokens))
        skip = None
        if case.get("fixture_only") and not synthetic:
            skip = "fixture_only"
        elif role not in manifest.capabilities:
            skip = "capability_unavailable"
        elif client is None:
            skip = "broker_preflight_failed"
        elif output_tokens > manifest.limits.output_tokens:
            skip = "output_budget"
        if skip:
            outcomes.append({"id": case_id, "capability": role, "state": "not_run", "reason": skip})
            continue
        prompt = case["prompt"]
        if synthetic and role != "rerank":
            prompt = (case_id + "\n" + prompt + "\n").ljust(context - 700, " ")
        samples = []
        for repeat in range(repeats):
            request = _request(case, prompt, manifest.digest, output_tokens, manifest.limits.timeout_ms,
                               f"portfolio:{case_id}:{repeat}")
            began = monotonic()
            response = client.infer(request)
            elapsed = (monotonic() - began) * 1000
            status = response["status"]
            expected = case.get("expect")
            if status == "completed" and expected in ("$vector", "$score"):
                observations[repeat][case_id] = response["output"]
                passed = True
            elif "expect_status" in case:
                passed = status == case["expect_status"]
            else:
                passed = status == "completed" and response["output"] == expected
            samples.append({"status": status, "passed": passed, "wall_ms": elapsed,
                            "metrics": response.get("metrics")})
        aggregate.extend(samples)
        outcomes.append({"id": case_id, "capability": role, "state": "measured", "attempts": repeats,
                         "expected_outcomes": sum(item["passed"] for item in samples),
                         "statuses": dict(Counter(item["status"] for item in samples)), "metrics": _measures(samples)})
    evaluated = {case["id"] for case in outcomes if case["state"] == "measured"}
    case_roles = {case["id"]: case["capability"] for case in cases}
    rank_results = []
    for ranking in rankings:
        members = {ranking[key] for key in ("anchor", "relevant", "distractor") if ranking[key] is not None}
        eligible = members <= evaluated
        rank_results.append({"id": ranking["id"], "capability": case_roles[ranking["relevant"]],
                             "attempts": repeats if eligible else 0,
                             "correct": sum(_rank_passed(ranking, row) for row in observations) if eligible else 0})
    return {"model_id": manifest.model_id, "model_digest": manifest.digest, "engine": manifest.engine,
            "target": manifest.target, "quantization": manifest.quantization, "context_limit": context,
            "weight_bytes": sum(item.size for item in manifest.files if item.role == "weights"),
            "timeout_ms": manifest.limits.timeout_ms, "prefill_tokens": manifest.limits.prefill_tokens,
            "kv_cache_bits": manifest.limits.kv_cache_bits,
            "fixture_padding": synthetic,
            "state": ("not_executed" if not aggregate else
                      "synthetic_measured" if synthetic else "unqualified_measurement"),
            "ranking": rank_results, "cases": outcomes, "attempts": len(aggregate),
            "expected_outcomes": sum(item["passed"] for item in aggregate),
            "metrics": _measures(aggregate) if aggregate else None}


def run_fixture(cases, rankings, context, repeats, baseline):
    with tempfile.TemporaryDirectory(prefix="vjstv-portfolio-") as temporary:
        root = Path(temporary).resolve()
        socket_path = root / "broker.sock"
        manifest = fixture_bundle(root / "bundle", cases, context, baseline)
        bundle = Bundle(root / "bundle", manifest, manifest.digest)
        with Broker(socket_path, bundle, enabled=lambda: True, approved=lambda _: True) as broker:
            server = Thread(target=broker.serve)
            server.start()
            try:
                routes = tuple(Route(manifest, socket_path, role, PURPOSE) for role in manifest.capabilities)
                client = Router(routes, admitted=lambda _: True, enabled=lambda: True)
                return evaluate(cases, rankings, manifest, client, repeats, context, synthetic=True)
            finally:
                broker.stopped.set()
                server.join()


def parse_cases(raw):
    version = raw["schema_version"]
    if version not in {"1", "2"} or raw.keys() != ({"schema_version", "cases", "rankings"} if version == "2"
                                                    else {"schema_version", "cases"}):
        raise ValueError("unsupported evaluation fixture")
    cases = raw["cases"]
    if not isinstance(cases, list) or not 1 <= len(cases) <= 128:
        raise ValueError("invalid portfolio size")
    by_id = {}
    for case in cases:
        key = opaque_id(case["id"], "evaluation case ID")
        if (len(key) > 120 or key in by_id or case["capability"] not in CAPABILITIES
                or ("expect" in case) == ("expect_status" in case)
                or ("fixture_only" in case and type(case["fixture_only"]) is not bool)
                or (set(case) - {"id", "capability", "prompt", "media", "expect", "expect_status",
                                 "fixture_only", "output_tokens", "output_schema", "functions"})):
            raise ValueError("invalid or duplicate portfolio case")
        media = case.get("media")
        if not isinstance(media, dict) and media not in _MEDIA_FIXTURES:
            raise ValueError("unknown generated media fixture")
        ceiling = number(case.get("output_tokens", 256), 1, 2048)
        request = Request.parse(_request(case, case["prompt"], "synthetic", ceiling, 5000, "validation"))
        expected = case.get("expect")
        if expected in ("$vector", "$score"):
            required = "$score" if request.capability == "rerank" else "$vector"
            if request.capability not in {"embedding", "audio_embedding", "rerank"} or expected != required:
                raise ValueError("incompatible ranking oracle")
        elif "expect_status" not in case:
            value = canonical(expected).decode() if request.functions or request.output_schema is not None else expected
            validate_result(request, value)
        elif not case.get("fixture_only") or case["expect_status"] not in {"out_of_memory", "invalid_output"}:
            raise ValueError("simulated failures are fixture-only")
        by_id[key] = case
    default_rank = {"id": "text-identity", "relevant": "duplicate-match",
                    "distractor": "duplicate-decoy", "anchor": "duplicate-query"}
    rankings = raw.get("rankings", [default_rank] if all(
        default_rank[k] in by_id for k in ("anchor", "relevant", "distractor")) else [])
    if not isinstance(rankings, list) or len(rankings) > 128:
        raise ValueError("invalid ranking tests")
    ranking_ids = set()
    for ranking in rankings:
        key = opaque_id(ranking["id"], "ranking ID")
        if set(ranking) != {"id", "anchor", "relevant", "distractor"} or key in ranking_ids:
            raise ValueError("invalid or duplicate ranking")
        ranking_ids.add(key)
        relevant, distractor, anchor = (ranking[k] for k in ("relevant", "distractor", "anchor"))
        ids = [relevant, distractor] if anchor is None else [relevant, distractor, anchor]
        if len(set(ids)) != len(ids) or not set(ids) <= by_id.keys():
            raise ValueError("invalid ranking members")
        members = [by_id[i] for i in ids]
        capabilities = {member["capability"] for member in members}
        allowed = {"rerank"} if anchor is None else {"embedding", "audio_embedding"}
        if (len(capabilities) != 1 or not capabilities <= allowed
                or any(member.get("expect") != ("$score" if anchor is None else "$vector") for member in members)):
            raise ValueError("ranking uses incompatible outputs")
        if anchor is None:
            if rerank_pair(members[0]["prompt"])[0] != rerank_pair(members[1]["prompt"])[0]:
                raise ValueError("a ranking must use the same query")
    return cases, rankings


def socket_client(manifest, socket):
    try:
        diagnostic = health(socket)
    except (OSError, ValueError, RecursionError):
        return "broker_unavailable", None
    if not isinstance(diagnostic, dict) or diagnostic.get("model_digest") != manifest.digest:
        return "broker_digest_mismatch", None
    if diagnostic.get("status") != "preflight_passed":
        return "broker_preflight_failed", None
    routes = tuple(Route(manifest, socket, role, PURPOSE) for role in manifest.capabilities)
    return "preflight_passed", Router(routes, admitted=lambda _: True, enabled=lambda: True)


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=3, choices=range(1, 21), metavar="1-20")
    parser.add_argument("--output", type=Path)
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("fixture")
    native = commands.add_parser("approved")
    native.add_argument("--manifest", type=Path, required=True)
    native.add_argument("--socket", type=Path, required=True)
    native.add_argument("--cases", type=Path, default=DEFAULT_SUITE,
                        help="operator-approved synthetic cases, with prompts sized for the local tokenizer")
    native.add_argument("--holdout-digest", help="independently frozen digest of an operator-supplied case file")
    args = parser.parse_args(argv)
    path = args.cases if args.mode == "approved" else DEFAULT_SUITE
    try:
        with path.open("rb") as file:
            case_bytes = file.read(MAX_SUITE_BYTES + 1)
        cases, rankings = parse_cases(decode(case_bytes, MAX_SUITE_BYTES))
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        parser.error("invalid evaluation fixture")
    digest = "sha256:" + sha256(case_bytes).hexdigest()
    holdout = getattr(args, "holdout_digest", None)
    if holdout is not None:
        public_suites = (DEFAULT_SUITE, ROOT / "cases.v1.json")
        public_cases = [parse_cases(decode(item.read_bytes(), MAX_SUITE_BYTES)) for item in public_suites]
        if (holdout != digest or (cases, rankings) in public_cases
                or any("output_tokens" not in case for case in cases if not case.get("fixture_only"))):
            parser.error("the pinned operator holdout must differ from the smoke suites and fix output budgets")
    readiness = "fixture"
    if args.mode == "fixture":
        runs = [run_fixture(cases, rankings, context, args.samples, baseline) for context in (4096, 16384)
                for baseline in ("fixture-exact", "fixture-weak")]
    else:
        try:
            manifest = read_manifest(args.manifest)
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            parser.error("invalid native manifest")
        if manifest.engine == "fixture" or PURPOSE not in manifest.purposes or not args.socket.is_absolute():
            parser.error("approved mode requires a native manifest, portfolio purpose and absolute socket")
        readiness, client = socket_client(manifest, args.socket)
        runs = [evaluate(cases, rankings, manifest, client, args.samples, manifest.limits.context_tokens)]
    report = {"schema_version": "2", "platform": platform.system(), "architecture": platform.machine(),
              "python_version": platform.python_version(),
              "visible_cpu_count": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count(),
              "host": host_snapshot(), "case_digest": digest, "suite": "pinned_holdout" if holdout else "smoke",
              "readiness": readiness, "image_frames_per_case": 1, "energy": {"state": "not_measured"},
              "runs": runs, "candidate_inventory": json.loads((ROOT / "candidates.v1.json").read_bytes())["candidates"]}
    output = json.dumps(report,indent=2,sort_keys=True,allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(output,encoding="utf-8")
    else:
        print(output,end="")
    return 0 if readiness in {"fixture", "preflight_passed"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
