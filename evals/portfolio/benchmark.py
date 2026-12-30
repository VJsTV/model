"""Run repeatable local broker measurements against the public synthetic portfolio."""
from __future__ import annotations

from argparse import ArgumentParser
import base64
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from math import ceil, sqrt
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
from vjstv.inference.client import Route, Router
from vjstv.contracts import opaque_id
from vjstv.inference.manifest import Bundle, CAPABILITIES, Manifest, canonical, read_manifest

ROOT = Path(__file__).resolve().parent
PURPOSE = "portfolio_eval"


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
    if name == "silence":
        target = BytesIO()
        with wave.open(target, "wb") as file:
            file.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            file.writeframes(b"\0\0" * 8000)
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
            value = [1.0, 0.1] if key != "duplicate-decoy" else [0.0, 1.0]
        else:
            value = case["expect"]
        vectors[key] = {"output": value}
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
        "engine":"fixture", "target":"cpu", "model_path":".", "capabilities":["coding","reasoning","text","vision","speech","embedding"],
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
                "peak_process_tree_rss_bytes", "peak_device_bytes"):
        values = [measurement[key] for measurement in metrics if measurement[key] is not None]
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


def evaluate(cases, manifest, client, repeats, context, *, synthetic=False):
    outcomes = []
    aggregate = []
    embeddings = {}
    for case in cases:
        if case["capability"] not in manifest.capabilities or (case.get("fixture_only") and not synthetic):
            outcomes.append({"id":case["id"], "capability":case["capability"], "state":"not_run"})
            continue
        case_id = case["id"]
        prompt = case["prompt"]
        if synthetic:
            prompt = (case_id + "\n" + prompt + "\n").ljust(context - 700, " ")
        samples = []
        for repeat in range(repeats):
            request = {"schema_version":"2","op":"infer","classification":"PUBLIC",
                "trace_id":f"portfolio:{case_id}:{repeat}","model_digest":manifest.digest,
                "capability":case["capability"],"purpose":PURPOSE,"prompt":prompt,
                "output_tokens":min(256,manifest.limits.output_tokens),"timeout_ms":manifest.limits.timeout_ms,
                "media":media_fixture(case.get("media")),"output_schema":case.get("output_schema"),
                "functions":case.get("functions",{})}
            began = monotonic()
            response = client.infer(request)
            elapsed = (monotonic() - began) * 1000
            status = response["status"]
            expected = case.get("expect")
            if expected == "$vector" and status == "completed":
                vector = response["output"]
                if isinstance(vector, list) and vector:
                    embeddings.setdefault(repeat, {})[case_id] = vector
                    passed = True
                else:
                    passed = False
            elif "expect_status" in case:
                passed = status == case["expect_status"]
            else:
                passed = status == "completed" and response["output"] == expected
            samples.append({"status":status,"passed":passed,"wall_ms":elapsed,"metrics":response.get("metrics")})
        aggregate.extend(samples)
        outcomes.append({"id":case_id,"capability":case["capability"],"state":"measured","attempts":repeats,
                         "expected_outcomes":sum(item["passed"] for item in samples),
                         "statuses":dict(Counter(item["status"] for item in samples)),"metrics":_measures(samples)})
    ranks = []
    for data in embeddings.values():
        if {"duplicate-query","duplicate-match","duplicate-decoy"} <= data.keys():
            right = _cosine(data["duplicate-query"], data["duplicate-match"])
            wrong = _cosine(data["duplicate-query"], data["duplicate-decoy"])
            ranks.append(right is not None and wrong is not None and right > wrong)
    return {"model_id":manifest.model_id,"model_digest":manifest.digest,"engine":manifest.engine,
            "target":manifest.target,"quantization":manifest.quantization,"context_limit":context,
            "fixture_padding":synthetic,"state":"synthetic_measured" if synthetic else "unqualified_measurement",
            "ranking":{"attempts":len(ranks),"correct":sum(ranks)},"cases":outcomes,
            "attempts":len(aggregate),"expected_outcomes":sum(item["passed"] for item in aggregate),
            "metrics":_measures(aggregate) if aggregate else None}


def run_fixture(cases, context, repeats, baseline):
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
                return evaluate(cases, manifest, client, repeats, context, synthetic=True)
            finally:
                broker.stopped.set()
                server.join()


def parse_cases(raw):
    if not isinstance(raw, dict) or raw.keys() != {"schema_version", "cases"} or raw["schema_version"] != "1":
        raise ValueError("unsupported evaluation fixture")
    cases = raw["cases"]
    if not isinstance(cases, list) or not 1 <= len(cases) <= 128:
        raise ValueError("invalid portfolio size")
    seen = set()
    for case in cases:
        key = opaque_id(case["id"], "evaluation case ID")
        if (key in seen or case["capability"] not in CAPABILITIES
                or not isinstance(case["prompt"], str) or not 1 <= len(case["prompt"]) <= 120000
                or case.get("media") not in {None, "blue", "red", "silence"}
                or ("expect" in case) == ("expect_status" in case)):
            raise ValueError("invalid or duplicate portfolio case")
        seen.add(key)
    return cases


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=3, choices=range(1, 21), metavar="1-20")
    parser.add_argument("--output", type=Path)
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("fixture")
    native = commands.add_parser("approved")
    native.add_argument("--manifest", type=Path, required=True)
    native.add_argument("--socket", type=Path, required=True)
    native.add_argument("--cases", type=Path, default=ROOT / "cases.v1.json",
                        help="operator-approved synthetic cases, with prompts sized for the local tokenizer")
    args = parser.parse_args(argv)
    path = args.cases if args.mode == "approved" else ROOT / "cases.v1.json"
    with path.open("rb") as file:
        case_bytes = file.read(4 * 1024**2 + 1)
    if len(case_bytes) > 4 * 1024**2:
        parser.error("evaluation fixture exceeds byte limit")
    try:
        cases = parse_cases(json.loads(case_bytes))
    except (ValueError, KeyError, TypeError, RecursionError):
        parser.error("invalid evaluation fixture")
    if args.mode == "fixture":
        runs = [run_fixture(cases, context, args.samples, baseline) for context in (4096,16384)
                for baseline in ("fixture-exact","fixture-weak")]
    else:
        manifest = read_manifest(args.manifest)
        if manifest.engine == "fixture" or PURPOSE not in manifest.purposes:
            parser.error("approved mode requires a native manifest with the portfolio purpose")
        routes = tuple(Route(manifest, args.socket, role, PURPOSE) for role in manifest.capabilities)
        client = Router(routes, admitted=lambda _: True, enabled=lambda: True)
        runs = [evaluate(cases, manifest, client, args.samples, manifest.limits.context_tokens)]
    report = {"schema_version":"1","platform":platform.system(),"architecture":platform.machine(),
        "python_version":platform.python_version(),"visible_cpu_count":len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count(),"case_digest":"sha256:" + sha256(case_bytes).hexdigest(),
        "image_frames_per_case":1,"runs":runs,
        "candidate_inventory":json.loads((ROOT / "candidates.v1.json").read_bytes())["candidates"]}
    output = json.dumps(report,indent=2,sort_keys=True,allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(output,encoding="utf-8")
    else:
        print(output,end="")


if __name__ == "__main__":
    main()
