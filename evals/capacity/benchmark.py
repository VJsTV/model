"""Benchmark local infrastructure against fixed, generated inputs."""
from __future__ import annotations

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import resource
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread
from time import monotonic, process_time, sleep

from vjstv.contracts import EvidenceRef, Visibility
from vjstv.index import EvidenceIndex
from vjstv.inference.broker import Broker
from vjstv.inference.client import Route, Router
from vjstv.inference.manifest import Bundle, Manifest, read_manifest
from vjstv.metrics.host import host_snapshot
from vjstv.metrics.telemetry import BrokerMetrics, distribution

ROOT = Path(__file__).resolve().parent
PURPOSE = "portfolio_eval"


def _summary(samples, unit):
    if not samples:
        return {"state":"NOT_EXECUTED", "unit":unit, "samples":0}
    return {"state":"MEASURED", "unit":unit, "samples":len(samples),
            "wall_ms":distribution([row[0] * 1000 for row in samples]),
            "units_per_second":distribution([row[1] / row[0] for row in samples]),
            "cpu_ms":distribution([row[2] * 1000 for row in samples if row[2] is not None]),
            "peak_rss_bytes":distribution([row[3] for row in samples if row[3] is not None])}


def retrieval(workload, repeats):
    index = EvidenceIndex()
    try:
        for i in range(workload["retrieval_documents"]):
            index.upsert(EvidenceRef(f"synthetic:{i}", "fixture-v1", f"source/{i}.txt", Visibility.PUBLIC, True),
                         f"Synthetic caption test marker{i}")
        count = workload["retrieval_queries_per_sample"]

        def run(search):
            samples = []
            for _ in range(repeats):
                started, cpu = monotonic(), process_time()
                for i in range(count):
                    matches = search(f"marker{i}")
                    if len(matches) != 1 or matches[0][0].evidence_id != f"synthetic:{i}":
                        raise RuntimeError("retrieval fixture mismatch")
                peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
                samples.append((monotonic() - started, count, process_time() - cpu, peak))
            return {**_summary(samples, "queries"), "rss_scope":"benchmark_process_high_water"}

        uncached = run(index.search)
        cached = lru_cache(maxsize=256)(index.search)
        for i in range(count):
            cached(f"marker{i}")
        return {"uncached":uncached, "warm_cache":run(cached),
                "cache_hits":cached.cache_info().hits,"cache_entries":cached.cache_info().currsize}
    finally:
        index.close()


def _ffmpeg(executable, args):
    return subprocess.run([executable, "-hide_banner", "-nostdin", "-nostats", "-benchmark", "-filter_threads", "1",
                           "-filter_complex_threads", "1", *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, timeout=15, check=True, text=True)


def media(workload, repeats):
    ffmpeg = shutil.which("ffmpeg")
    frame_count = workload["video_frames_per_sample"]
    image_count = workload["image_frames_per_sample"]
    seconds = workload["audio_seconds_per_sample"]
    video = f'testsrc2=size={workload["video_width"]}x{workload["video_height"]}:rate={workload["video_fps"]}'
    cases = {
        "image_resize":("frames",image_count,["-f","lavfi","-i","color=c=blue:s=640x480:r=24","-frames:v",str(image_count),"-vf","scale=224:224"]),
        "audio_resample":("audio_seconds",seconds,["-f","lavfi","-i","anullsrc=r=48000:cl=mono","-t",str(seconds),"-ar","16000"]),
        "video_analysis_preprocess":("frames",frame_count,["-f","lavfi","-i",video,"-frames:v",str(frame_count),"-vf","scale=160:90,format=gray","-an"]),
        "broadcast_encoding":("frames",frame_count,["-f","lavfi","-i",video,"-frames:v",str(frame_count),"-c:v","libx264","-preset","ultrafast","-an"]),
    }
    results = {}
    for name,(unit,count,args) in cases.items():
        # Fixed commands accept generated lavfi sources and discard output to the null muxer.
        try:
            samples = []
            if ffmpeg is None:
                results[name] = {**_summary(samples, unit), "reason":"ffmpeg_unavailable"}
                continue
            for _ in range(repeats):
                started = monotonic()
                receipt = _ffmpeg(ffmpeg, [*args,"-threads","1","-f","null","-"])
                elapsed = monotonic() - started
                cpu = re.search(r"bench: utime=([0-9.]+)s stime=([0-9.]+)s", receipt.stderr)
                rss = re.search(r"bench: maxrss=(\d+)KiB", receipt.stderr)
                samples.append((elapsed, count, sum(map(float, cpu.groups())) if cpu else None,
                                int(rss[1]) * 1024 if rss and int(rss[1]) else None))
            results[name] = {**_summary(samples, unit), "rss_scope":"ffmpeg_process_high_water"}
        except (OSError, subprocess.SubprocessError):
            results[name] = {**_summary([], unit), "reason":"codec_or_workload_unavailable"}
    return results


def fixture_bundle(root):
    root.mkdir()
    files = {"vectors.json": ("fixture", b'{"cancel probe":{"sleep_ms":500}}'), "LICENSE": ("license", b"Synthetic public fixture\n")}
    inventory = []
    for name,(role,body) in files.items():
        (root / name).write_bytes(body)
        inventory.append({"path":name,"role":role,"size":len(body),"sha256":sha256(body).hexdigest()})
    manifest=Manifest.parse({"schema_version":"1","model_id":"capacity-fixture","revision":"v1","engine":"fixture",
        "target":"cpu","model_path":".","capabilities":["text"],"purposes":[PURPOSE],"packages":{},
        "license_id":"LicenseRef-Synthetic","license_review":"fixture-capacity","quantization":"fixture","files":inventory,
        "limits":{"context_tokens":4096,"output_tokens":64,"timeout_ms":2000,"cpu_threads":1,"ram_mib":256,
                  "gpu_device":None,"gpu_memory_mib":0,"gpu_fraction_percent":0,"gpu_layers":0}})
    return Bundle(root, manifest, manifest.digest)


def inference(root, bundle, workload, repeats):
    manifest = bundle.manifest
    preflight = manifest.preflight()
    if preflight != "preflight_passed":
        return {"state":"NOT_EXECUTED", "reason":preflight,"engine":manifest.engine,"target":manifest.target}
    if "text" not in manifest.capabilities or PURPOSE not in manifest.purposes:
        return {"state":"NOT_EXECUTED","reason":"fixture_purpose_unavailable","engine":manifest.engine,"target":manifest.target}
    path = root / "broker.sock"
    metrics = BrokerMetrics()
    with Broker(path,bundle,enabled=lambda:True,approved=lambda key:key == manifest.digest,
                queue=workload["broker_queue"],metrics=metrics) as broker:
        server = Thread(target=broker.serve)
        server.start()
        client = Router((Route(manifest,path,"text",PURPOSE),),admitted=lambda _:True,enabled=lambda:True)
        ceiling = min(workload["broker_output_ceiling"],manifest.limits.output_tokens)
        prompt = "Local benchmark fixture.\n" + "offline workload " * workload["broker_prompt_repetitions"]

        def request(text=prompt, cancel=None):
            return client.infer({"schema_version":"2","op":"infer","classification":"PUBLIC","trace_id":"synthetic-capacity",
                "model_digest":manifest.digest,"capability":"text","purpose":PURPOSE,"prompt":text,
                "output_tokens":ceiling,"timeout_ms":manifest.limits.timeout_ms,"media":None,"output_schema":None,"functions":{}},
                cancelled=cancel)

        try:
            serial = []
            tokens = []
            statuses = []
            for _ in range(repeats):
                start = monotonic()
                result = request()
                elapsed = monotonic() - start
                statuses.append(result["status"])
                if result["status"] == "completed":
                    counters = result["metrics"]
                    serial.append((elapsed,1,None,counters["peak_worker_rss_bytes"]))
                    tokens.append(counters["output_tokens"] / elapsed)
            width = workload["broker_burst_clients"]
            barrier = Barrier(width)

            def burst():
                barrier.wait(timeout=2)
                return request()["status"]

            began = monotonic()
            with ThreadPoolExecutor(max_workers=width) as pool:
                futures = [pool.submit(burst) for _ in range(width)]
                burst_status = [item.result() for item in futures]
            burst_wall = monotonic() - began
            cancellation = None
            if manifest.engine == "fixture":
                cancel = Event()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(request,"cancel probe",cancel.is_set)
                    deadline = monotonic() + 1
                    while not metrics.snapshot()["active"] and monotonic() < deadline:
                        sleep(.005)
                    cancel.set()
                    cancellation = future.result()["status"]
                    while metrics.snapshot()["active"] and monotonic() < deadline:
                        sleep(.005)
            return {"state":"MEASURED" if serial else "FAILED", "engine":manifest.engine,"target":manifest.target,
                    "artifact_digest":manifest.digest,"quantization":manifest.quantization,
                    "token_accounting":"fixture_bytes" if manifest.engine == "fixture" else "model_tokens",
                    "cold_requests":_summary(serial,"requests"),"cold_attempt_outcomes":statuses,
                    "end_to_end_tokens_per_second":distribution(tokens),"burst_wall_seconds":burst_wall,
                    "burst_outcomes":burst_status,"cancellation_probe":cancellation,"telemetry":metrics.snapshot()}
        finally:
            broker.stopped.set()
            server.join(timeout=3)


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--samples",type=int,choices=range(1,21),default=5,metavar="1-20")
    parser.add_argument("--output",type=Path)
    parser.add_argument("--manifest",type=Path)
    parser.add_argument("--bundle",type=Path)
    parser.add_argument("--approved-digest")
    args=parser.parse_args()
    if any((args.manifest,args.bundle,args.approved_digest)) and not all((args.manifest,args.bundle,args.approved_digest)):
        parser.error("native replay requires the manifest, local bundle and approved digest")
    workload_bytes=(ROOT/"workloads.v1.json").read_bytes()
    workload=json.loads(workload_bytes)
    if workload.get("schema_version") != "1":
        parser.error("unsupported workload version")
    with TemporaryDirectory(prefix="vjstv-capacity-") as temporary:
        root=Path(temporary).resolve()
        bundle = Bundle(args.bundle,read_manifest(args.manifest),args.approved_digest) if args.manifest else fixture_bundle(root/"bundle")
        tools = {"ffmpeg":None}
        if executable := shutil.which("ffmpeg"):
            try:
                tools["ffmpeg"] = subprocess.check_output([executable,"-version"],text=True,timeout=3).splitlines()[0].split()[2]
            except (OSError,subprocess.SubprocessError,IndexError):
                pass
        report={"schema_version":"1","observed_at":datetime.now(timezone.utc).isoformat(),
                "workload_digest":sha256(workload_bytes).hexdigest(),"environment":host_snapshot(),"tools":tools,
                "retrieval":retrieval(workload,args.samples),"media":media(workload,args.samples),
                "inference":inference(root,bundle,workload,args.samples)}
    value=json.dumps(report,indent=2,sort_keys=True,allow_nan=False)+"\n"
    if args.output:
        args.output.write_text(value,encoding="utf-8")
    else:
        print(value,end="")


if __name__ == "__main__":
    main()
