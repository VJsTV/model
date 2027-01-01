"""Run fixed media commands in a descriptor-only Linux worker."""

from __future__ import annotations

from array import array
from collections.abc import Callable
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from hashlib import file_digest
import os
from pathlib import Path
import selectors
import signal
import socket
import stat
import subprocess
import sys
from time import monotonic
from typing import BinaryIO

from ..contracts import ContractError, opaque_id
from ..release_policy import require_digest


class ProcessingError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Pin:
    path: Path
    sha256: str

    def __post_init__(self):
        if not isinstance(self.path, Path) or not self.path.is_absolute():
            raise ContractError("absolute approved tool path required")
        require_digest(self.sha256)

    @contextmanager
    def open(self):
        try:
            descriptor = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            raise ProcessingError("tool_unavailable") from None
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
                raise ProcessingError("unsafe_tool")
            if file_digest(stream, "sha256").hexdigest() != self.sha256:
                raise ProcessingError("tool_digest_mismatch")
            yield descriptor


@dataclass(frozen=True, slots=True)
class Toolchain:
    ffmpeg: Pin
    ffprobe: Pin
    lockdown: Pin
    ffmpeg_release: str
    ffprobe_release: str

    def __post_init__(self):
        if any(not isinstance(pin, Pin) for pin in (self.ffmpeg, self.ffprobe, self.lockdown)):
            raise ContractError("pinned worker tools required")
        opaque_id(self.ffmpeg_release, "encoder release")
        opaque_id(self.ffprobe_release, "probe release")


@dataclass(frozen=True, slots=True)
class Limits:
    input_bytes: int = 256 * 1024**2
    output_bytes: int = 128 * 1024**2
    log_bytes: int = 256 * 1024
    wall_seconds: int = 60
    cpu_seconds: int = 45
    memory_mib: int = 2048
    duration_ms: int = 120_000
    max_pixels: int = 1920 * 1080
    peak_fps: int = 60

    def __post_init__(self):
        for value, maximum in (
            (self.input_bytes, 2 * 1024**3),
            (self.output_bytes, 1024**3),
            (self.log_bytes, 256 * 1024),
            (self.wall_seconds, 300),
            (self.cpu_seconds, 300),
            (self.memory_mib, 8192),
            (self.duration_ms, 600_000),
            (self.max_pixels, 4096 * 2160),
            (self.peak_fps, 120),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ContractError("invalid media worker limits")


Stop = Callable[[], str | None]
_LAUNCHER = Path(__file__).with_name("_launch.py").resolve()


class Worker:
    """The recipe layer owns argv. No user-authored arguments are accepted there."""

    def __init__(self, tools: Toolchain, limits: Limits = Limits()):
        if not isinstance(tools, Toolchain) or not isinstance(limits, Limits):
            raise ContractError("pinned worker and limits required")
        self.tools = tools
        self.limits = limits

    def _run(
        self, pin: Pin, args: tuple[str, ...], source: BinaryIO, output: BinaryIO | None, stop: Stop
    ):
        limits = self.limits
        check_stop(stop)
        with ExitStack() as cleanup:
            binary = cleanup.enter_context(pin.open())
            guard = cleanup.enter_context(self.tools.lockdown.open())
            try:
                # Reopen the same inode read-only with a fresh offset, even when probing a derivative.
                media = os.open(f"/proc/self/fd/{source.fileno()}", os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                raise ProcessingError("invalid_job_descriptor") from None
            cleanup.callback(os.close, media)
            source_stat = os.fstat(media)
            if not stat.S_ISREG(source_stat.st_mode):
                raise ProcessingError("invalid_job_descriptor")
            if output is not None:
                target_stat = os.fstat(output.fileno())
                if not stat.S_ISREG(target_stat.st_mode) or os.path.samestat(
                    source_stat, target_stat
                ):
                    raise ProcessingError("invalid_job_descriptor")
            sender, receiver = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            cleanup.enter_context(sender)
            cleanup.enter_context(receiver)
            ready_read, ready_write = os.pipe()
            cleanup.callback(os.close, ready_read)
            try:
                process = subprocess.Popen(
                    (
                        sys.executable,
                        "-I",
                        str(_LAUNCHER),
                        str(binary),
                        str(guard),
                        str(ready_write),
                        str(receiver.fileno()),
                        str(limits.cpu_seconds),
                        str(limits.memory_mib * 1024**2),
                        str(limits.output_bytes),
                        *args,
                    ),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL if output is not None else subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                    pass_fds=(binary, guard, ready_write, receiver.fileno()),
                    env={"LC_ALL": "C", "PATH": "/nonexistent"},
                )
            except OSError:
                raise ProcessingError("worker_unavailable") from None
            finally:
                os.close(ready_write)
                receiver.close()

            def authorize_descriptors():
                descriptors = array("i", [media])
                if output is not None:
                    descriptors.append(output.fileno())
                check_stop(stop)
                try:
                    sender.sendmsg(
                        [b"B" if output is not None else b"I"],
                        [(socket.SOL_SOCKET, socket.SCM_RIGHTS, descriptors)],
                    )
                except OSError:
                    raise ProcessingError("isolation_unconfirmed") from None

            with process:
                try:
                    return self._collect(process, ready_read, stop, authorize_descriptors)
                finally:
                    if process.poll() is None:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass

    def _collect(self, process, ready_fd, stop, authorize_descriptors):
        expires = monotonic() + self.limits.wall_seconds
        captured = bytearray()
        output_size = 0
        readiness = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(ready_fd, selectors.EVENT_READ, "readiness")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            if process.stdout is not None:
                selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            while selector.get_map() or process.poll() is None:
                check_stop(stop)
                remaining = expires - monotonic()
                if remaining <= 0:
                    raise ProcessingError("worker_timeout")
                for event, _ in selector.select(min(0.05, remaining)):
                    chunk = os.read(event.fd, 4096)
                    if not chunk:
                        selector.unregister(event.fileobj)
                    elif event.data == "readiness":
                        readiness.extend(chunk)
                        if readiness != b"R":
                            raise ProcessingError("isolation_unconfirmed")
                        authorize_descriptors()
                    else:
                        output_size += len(chunk)
                        if output_size > self.limits.log_bytes:
                            raise ProcessingError("worker_output_limit")
                        if event.data == "stdout":
                            captured.extend(chunk)
        if readiness != b"R":
            raise ProcessingError("isolation_unconfirmed")
        if process.wait():
            raise ProcessingError(
                "output_quota" if process.returncode == -signal.SIGXFSZ else "worker_failed"
            )
        check_stop(stop)
        return bytes(captured)


def check_stop(stop: Stop):
    reason = stop()
    if reason is not None:
        raise ProcessingError(reason)
