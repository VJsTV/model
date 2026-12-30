"""One bounded, disposable process per local inference request."""
from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import tempfile
from time import monotonic

from .manifest import Bundle, canonical
from .wire import MAX_REQUEST, MAX_RESPONSE, decode


class Stop(Exception):
    """A stable, content-free stop reason."""


class Worker:
    def __init__(self, bundle: Bundle):
        self.bundle = bundle

    def run(self, job: dict, deadline: float, cancelled: Callable[[], bool]) -> dict:
        manifest = self.bundle.manifest
        limits = manifest.limits
        package_root = str(Path(__file__).resolve().parents[2])
        code = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
                "from vjstv.inference.worker import main; main()")
        payload = canonical({"manifest": decode(manifest.wire, 128 * 1024),
                             "root": str(self.bundle.root), "job": job})
        with tempfile.TemporaryDirectory(prefix="vjstv-inference-") as private:
            env = {"HOME": private, "TMPDIR": private, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
                   "HF_HUB_DISABLE_TELEMETRY": "1", "VLLM_HOST_IP": "127.0.0.1", "VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1",
                   "OMP_NUM_THREADS": str(limits.cpu_threads), "OPENBLAS_NUM_THREADS": str(limits.cpu_threads),
                   "MKL_NUM_THREADS": str(limits.cpu_threads), "TOKENIZERS_PARALLELISM": "false",
                   "CUDA_VISIBLE_DEVICES": str(limits.gpu_device) if manifest.target == "nvidia" else ""}
            if cancelled():
                raise Stop("cancelled")
            if monotonic() >= deadline:
                raise Stop("timeout")
            with subprocess.Popen([sys.executable, "-I", "-c", code, package_root], cwd=private, env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  start_new_session=True) as process:
                try:
                    sampled_peak = 0
                    next_sample = 0.0

                    def monitor():
                        nonlocal sampled_peak, next_sample
                        if sys.platform == "linux" and manifest.target != "cpu" and monotonic() >= next_sample:
                            next_sample = monotonic() + 0.1
                            sampled_peak = max(sampled_peak, _linux_rss(process.pid))
                            if sampled_peak > limits.ram_mib * 1024**2:
                                raise Stop("out_of_memory")
                        return cancelled()

                    response = self._communicate(process, payload, deadline, monitor)
                    if not response:
                        raise Stop("worker_failed")
                    result = decode(response, MAX_RESPONSE)
                    if not isinstance(result, dict):
                        raise Stop("worker_failed")
                    if result.get("status") == "completed":
                        result["metrics"]["peak_process_tree_rss_bytes"] = sampled_peak or None
                    return result
                finally:
                    # Kill the process group on every path, including a failed worker with live children.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()

    @staticmethod
    def _communicate(process, payload, deadline, cancelled):
        if len(payload) > MAX_REQUEST * 2:
            raise Stop("input_budget")
        remaining = memoryview(payload)
        output = bytearray()
        with selectors.DefaultSelector() as selector:
            os.set_blocking(process.stdin.fileno(), False)
            os.set_blocking(process.stdout.fileno(), False)
            selector.register(process.stdin, selectors.EVENT_WRITE)
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                if cancelled():
                    raise Stop("cancelled")
                left = deadline - monotonic()
                if left <= 0:
                    raise Stop("timeout")
                for key, event in selector.select(min(0.025, left)):
                    if event == selectors.EVENT_WRITE:
                        try:
                            remaining = remaining[os.write(key.fd, remaining):]
                        except BrokenPipeError:
                            remaining = remaining[len(remaining):]
                        if not remaining:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                    else:
                        part = os.read(key.fd, 8192)
                        if not part:
                            selector.unregister(key.fileobj)
                        output.extend(part)
                        if len(output) > MAX_RESPONSE:
                            raise Stop("output_budget")
        return bytes(output)


def _linux_rss(pid: int) -> int:
    pending = [pid]
    visited = set()
    pages = 0
    while pending and len(visited) < 128:
        item = pending.pop()
        if item in visited:
            continue
        visited.add(item)
        path = Path("/proc") / str(item)
        try:
            pages += int((path / "statm").read_text().split()[1])
            for task in (path / "task").iterdir():
                try:
                    pending.extend(map(int, (task / "children").read_text().split()))
                except FileNotFoundError:
                    continue
        except FileNotFoundError:
            continue
    return pages * os.sysconf("SC_PAGE_SIZE")
