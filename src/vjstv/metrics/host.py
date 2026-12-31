"""Read local hardware counters without device names, serials or payloads."""
from __future__ import annotations

import os
from pathlib import Path
import platform
import shutil
import subprocess


def _limit(path):
    try:
        raw = path.read_text().strip()
        return int(raw) if raw.isdecimal() else None
    except OSError:
        return None


def _cgroups(root):
    # Walk the cgroup hierarchy since an ancestor can impose the tighter limit.
    try:
        line = next(line for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::"))
        relative = line.partition("0::")[2].lstrip("/")
    except (OSError, StopIteration):
        relative = ""
    current = (root / relative).resolve()
    return (current, *[path for path in current.parents if path.is_relative_to(root)]) if current.is_relative_to(root) else (root,)


def _linux_limits(root):
    memory = []
    cpu = []
    for path in _cgroups(root):
        limit = _limit(path / "memory.max")
        if limit is not None:
            memory.append(limit)
        try:
            quota, period = (path / "cpu.max").read_text().split()
            if quota.isdecimal() and period.isdecimal() and int(period) > 0:
                cpu.append(int(quota) / int(period))
        except (OSError, ValueError):
            continue
    return min(memory, default=None), min(cpu, default=None)


def _run(command):
    return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=3,
                          text=True).stdout


def _nvidia(executable):
    if executable is None:
        return None
    try:
        rows = _run([executable,"--query-gpu=memory.total,memory.used,utilization.gpu","--format=csv,noheader,nounits"])
        devices = []
        for rank, row in enumerate(rows.strip().splitlines()):
            fields = row.split(",")
            if len(fields) != 3 or rank >= 32:
                return None
            total, used, utilization = [int(field.strip()) if field.strip().isdecimal() else None for field in fields]
            devices.append({"ordinal":rank, "vram_total_bytes":None if total is None else total * 1024**2,
                            "vram_used_bytes":None if used is None else used * 1024**2,
                            "gpu_utilization_pct":utilization if utilization is not None and utilization <= 100 else None})
        return devices or None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def host_snapshot():
    system, arch = platform.system(), platform.machine()
    try:
        cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
        memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        memory = memory if memory > 0 else None
    except (OSError, ValueError):
        cpus, memory = os.cpu_count(), None
    apple = system == "Darwin" and arch == "arm64"
    if system == "Darwin":
        try:
            memory = int(_run(["/usr/sbin/sysctl", "-n", "hw.memsize"]).strip())
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    memory_limit, cpu_limit = _linux_limits(Path("/sys/fs/cgroup")) if system == "Linux" else (None, None)
    devices = _nvidia(shutil.which("nvidia-smi")) if system == "Linux" else None
    return {"system":system,"architecture":arch,"python":platform.python_version(),"visible_cpus":cpus,
            "host_ram_bytes":memory,"cgroup_memory_limit_bytes":memory_limit,"cpu_quota_cores":cpu_limit,
            "apple_unified_memory":apple,"nvidia_devices":devices}
