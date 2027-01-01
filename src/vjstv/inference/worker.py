"""Isolated process entry point. Native imports occur only inside the worker."""
from __future__ import annotations

import math
import os
from pathlib import Path
import resource
import sys
from time import monotonic, sleep

from .manifest import Manifest, canonical
from .wire import MAX_REQUEST, MAX_RESPONSE, decode


class BackendStop(Exception):
    """A fixed failure category whose detail stays inside the worker."""


def _limit(kind, limit):
    _, hard = resource.getrlimit(kind)
    bounded = min(limit, hard) if hard != resource.RLIM_INFINITY else limit
    resource.setrlimit(kind, (bounded, bounded))


def _resources(manifest):
    policy = manifest.limits
    _limit(resource.RLIMIT_CORE, 0)
    _limit(resource.RLIMIT_CPU, max(1, math.ceil(policy.timeout_ms * policy.cpu_threads / 1000)))
    if manifest.target == "cpu":
        _limit(resource.RLIMIT_AS, policy.ram_mib * 1024**2)
    if hasattr(os, "sched_getaffinity"):
        cpus = sorted(os.sched_getaffinity(0))[:policy.cpu_threads]
        os.sched_setaffinity(0, cpus)


def budget(token_count, job, manifest):
    if type(token_count) is not int or token_count < 1:
        raise BackendStop("invalid_input")
    if token_count + job["output_tokens"] > manifest.limits.context_tokens:
        raise BackendStop("context_budget")


def _fixture(root, manifest, job, start):
    pin = next(item for item in manifest.files if item.role == "fixture")
    with (root / pin.path).open("rb") as file:
        vectors = decode(file.read(65537), 65536)
    loaded = monotonic()
    count = len(job["prompt"].encode())
    budget(count, job, manifest)
    behavior = vectors.get(job.get("fixture_key", ""), {})
    if behavior.get("sleep_ms"):
        sleep(min(60, behavior["sleep_ms"] / 1000))
    if behavior.get("failure") == "out_of_memory":
        raise MemoryError()
    if behavior.get("failure") == "worker_exit":
        os._exit(5)
    if job.get("evidence"):
        ref = job["evidence"][0]
        output = canonical({"claims": [{"id": ref["id"], "revision": ref["revision"],
                                        "quote": ref["text"][:120]}]}).decode()
    else:
        defaults = {"speech": "", "embedding": [1.0, 0.0], "audio_embedding": [1.0, 0.0], "rerank": 0.0}
        output = behavior.get("output", defaults.get(job["capability"], "fixture"))
    tokens = len(output.encode()) if isinstance(output, str) else 0
    return output, count, tokens, loaded - start, (monotonic() - start if tokens else None), None


def _run(manifest, root, job):
    start = monotonic()
    _resources(manifest)
    if manifest.engine == "fixture":
        result = _fixture(root, manifest, job, start)
    else:
        from .backends import BACKENDS
        result = BACKENDS[manifest.engine](root / manifest.model_path, manifest, job, start)
    output, input_tokens, output_tokens, load, first, device_peak = result
    if output_tokens > job["output_tokens"]:
        raise BackendStop("output_budget")
    usage = resource.getrusage(resource.RUSAGE_SELF)
    elapsed = monotonic() - start
    peak = usage.ru_maxrss
    if sys.platform != "darwin":
        peak *= 1024
    return {"status": "completed", "output": output, "metrics": {
        "input_tokens": input_tokens, "output_tokens": output_tokens, "load_ms": load * 1000,
        "first_token_ms": first * 1000 if first is not None else None,
        "peak_worker_rss_bytes": peak, "peak_device_bytes": device_peak,
        "worker_cpu_ms": (usage.ru_utime + usage.ru_stime) * 1000,
        "decode_tokens_per_second": (output_tokens - 1) / (elapsed - first)
        if manifest.engine != "fixture" and first is not None and elapsed > first and output_tokens > 1 else None,
    }}


def main():
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as protocol:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
            os.dup2(sink.fileno(), sys.stderr.fileno())
        try:
            raw = decode(sys.stdin.buffer.read(MAX_REQUEST * 2 + 1), MAX_REQUEST * 2)
            manifest = Manifest.parse(raw["manifest"])
            reply = _run(manifest, Path(raw["root"]), raw["job"])
        except BackendStop as exc:
            reply = {"status": str(exc)}
        except MemoryError:
            reply = {"status": "out_of_memory"}
        except Exception:
            reply = {"status": "runtime_error"}
        data = canonical(reply)
        if len(data) > MAX_RESPONSE:
            data = canonical({"status": "output_budget"})
        protocol.write(data)
