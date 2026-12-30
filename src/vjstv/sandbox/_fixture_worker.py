"""Trusted Linux bootstrap. Fixture code runs only after kernel lockdown."""
from __future__ import annotations

import ctypes
import errno
import json
import os
import resource
import socket  # Preloaded for the fixture's benign network-denial check.
import sys
import time  # Preloaded for duration and cancellation fixtures.

_SCMP_ALLOW = 0x7FFF0000
_SCMP_ERRNO = 0x00050000
_PR_SET_NO_NEW_PRIVS = 38
_SCMP_FLTATR_CTL_TSYNC = 4
_ALLOWED = (
    b"write", b"close", b"exit", b"exit_group", b"fstat",
    b"brk", b"mmap", b"mprotect", b"munmap", b"mremap", b"madvise",
    b"clock_gettime", b"clock_nanosleep", b"nanosleep", b"futex", b"sched_yield",
    b"getpid", b"gettid", b"rt_sigreturn",
)


def _limit(cpu_seconds: int, memory_mib: int) -> None:
    memory = memory_mib * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 1))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))


def _lockdown() -> None:
    if sys.platform != "linux" or os.geteuid() == 0:
        raise OSError("non-root Linux worker required")
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError("cannot establish no-new-privileges")
    lib = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.restype = None
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_syscall_resolve_name.restype = ctypes.c_int
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_attr_set.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    context = lib.seccomp_init(_SCMP_ERRNO | errno.EPERM)
    if not context:
        raise OSError("cannot initialize syscall policy")
    try:
        if lib.seccomp_attr_set(context, _SCMP_FLTATR_CTL_TSYNC, 1) != 0:
            raise OSError("cannot require thread-wide confinement")
        for name in _ALLOWED:
            number = lib.seccomp_syscall_resolve_name(name)
            if number < 0 or lib.seccomp_rule_add(context, _SCMP_ALLOW, number, 0) != 0:
                raise OSError("cannot configure syscall policy")
        if lib.seccomp_load(context) != 0:
            raise OSError("cannot enforce syscall policy")
    finally:
        lib.seccomp_release(context)


def main() -> None:
    job_path, marker = sys.argv[1:]
    marker_fd = int(marker)
    try:
        with open(job_path, "rb") as job:
            spec = json.loads(job.read(256 * 1024 + 1))
        _limit(spec["cpu_seconds"], spec["memory_mib"])
        sys.path.clear()
        sys.argv[:] = ["fixture"]
        _lockdown()
    except (OSError, ValueError, TypeError, KeyError):
        os._exit(125)

    # The fixture inherits only the standard streams. The readiness pipe is closed first.
    write, terminate, encode = os.write, os._exit, json.dumps
    write(marker_fd, b"R")
    os.close(marker_fd)
    try:
        namespace = {"__name__": "fixture", "__file__": spec["path"]}
        exec(compile(spec["source"], spec["path"], "exec", dont_inherit=True), namespace)
        routine = namespace[spec["function"]]
        results = [routine(*arguments) for arguments in spec["arguments"]]
        response = encode({"results": results}, allow_nan=False, separators=(",", ":")).encode()
        write(1, response)
    except MemoryError:
        write(1, b'{"error":"memory_limit"}')
        terminate(70)
    except BaseException:
        terminate(1)
    terminate(0)


if __name__ == "__main__":
    main()
