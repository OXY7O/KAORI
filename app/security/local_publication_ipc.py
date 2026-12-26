"""Bounded one-shot local publication framing and authenticated peer identity."""

from __future__ import annotations

import json
import socket
import struct
from time import monotonic

MAX_FRAME = 8192


def peer_uid(connection: socket.socket) -> int:
    _, uid, _ = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid


def send_frame(connection: socket.socket, data: dict[str, object]) -> None:
    raw = json.dumps(data, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    if not 0 < len(raw) <= MAX_FRAME:
        raise ValueError('Invalid publication frame')
    connection.sendall(struct.pack('!I', len(raw)) + raw)


def read_frame(connection: socket.socket) -> dict[str, object]:
    deadline = monotonic() + 15

    def read_exact(length: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < length:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError('Publication frame deadline expired')
            connection.settimeout(remaining)
            chunk = connection.recv(length - len(chunks))
            if not chunk:
                raise ValueError('Incomplete publication frame')
            chunks.extend(chunk)
        return bytes(chunks)

    length = struct.unpack('!I', read_exact(4))[0]
    if not 0 < length <= MAX_FRAME:
        raise ValueError('Invalid publication frame')
    raw = read_exact(length)
    data = json.loads(raw)
    if json.dumps(data, separators=(',', ':'), ensure_ascii=True).encode('ascii') != raw:
        raise ValueError('Noncanonical publication frame')
    if not isinstance(data, dict):
        raise ValueError('Invalid publication frame')
    return data
