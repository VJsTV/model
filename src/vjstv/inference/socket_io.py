"""Length-prefixed frames with one absolute deadline and optional cancellation."""
from __future__ import annotations

from collections.abc import Callable
import socket
import struct
from time import monotonic


class Cancelled(Exception):
    pass


def _remaining(deadline, cancelled):
    if cancelled is not None and cancelled():
        raise Cancelled()
    left = deadline - monotonic()
    if left <= 0:
        raise TimeoutError("inference deadline exceeded")
    return min(left, 0.025) if cancelled is not None else left


def read_frame(conn: socket.socket, deadline: float, maximum: int,
               cancelled: Callable[[], bool] | None = None) -> bytes:
    def exact(size):
        data = bytearray()
        while len(data) < size:
            conn.settimeout(_remaining(deadline, cancelled))
            try:
                part = conn.recv(size - len(data))
            except TimeoutError:
                continue
            if not part:
                raise ValueError("truncated frame")
            data.extend(part)
        return bytes(data)

    (size,) = struct.unpack("!I", exact(4))
    if not 0 < size <= maximum:
        raise ValueError("invalid frame size")
    return exact(size)


def write_frame(conn: socket.socket, payload: bytes, deadline: float,
                cancelled: Callable[[], bool] | None = None) -> None:
    data = memoryview(struct.pack("!I", len(payload)) + payload)
    while data:
        conn.settimeout(_remaining(deadline, cancelled))
        try:
            sent = conn.send(data)
        except TimeoutError:
            continue
        if not sent:
            raise ValueError("closed socket")
        data = data[sent:]
