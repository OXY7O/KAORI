"""Move only opaque TLS bytes between a private bridge and reviewer loopback."""

from __future__ import annotations

import os
import select
import socket
from collections.abc import Callable
from time import monotonic

REVIEW_PORT = 5444
_LIMIT = 262144


def copy_tls(
    local_read: int,
    local_write: int,
    upstream: socket.socket,
    *,
    lifetime: float | None = 25,
    max_bytes: int | None = _LIMIT,
    close_local_input: Callable[[], None] | None = None,
    guard: Callable[[], None] | None = None,
) -> None:
    """Nonblocking, bounded duplex copy with half-close; never parse or terminate TLS."""
    fd = upstream.fileno()
    original = {n: os.get_blocking(n) for n in {local_read, local_write, fd}}
    to_upstream, to_local = bytearray(), bytearray()
    request_open, response_open = True, True
    sent_shutdown = False
    transferred = 0
    deadline = None if lifetime is None else monotonic() + lifetime
    try:
        for n in original:
            os.set_blocking(n, False)
        while response_open or to_local or (close_local_input is not None and (request_open or to_upstream)):
            if guard is not None:
                guard()
            if close_local_input is not None and not response_open and not to_local and local_write in original:
                os.set_blocking(local_write, original.pop(local_write))
                close_local_input()
            if not request_open and not to_upstream and not sent_shutdown:
                upstream.shutdown(socket.SHUT_WR)
                sent_shutdown = True
            remaining = None if deadline is None else deadline - monotonic()
            if remaining is not None and remaining <= 0:
                return
            readers = ([local_read] if request_open and len(to_upstream) < 32768 else []) + (
                [fd] if response_open and len(to_local) < 32768 else []
            )
            writers = ([fd] if to_upstream else []) + ([local_write] if to_local else [])
            timeout = (0.5 if remaining is None else min(remaining, 0.5)) if guard is not None else remaining
            readable, writeable, _ = select.select(readers, writers, [], timeout)
            if guard is not None:
                guard()
            for n in readable:
                try:
                    part = os.read(n, 16384)
                except BlockingIOError:
                    continue
                if not part:
                    if n == fd:
                        response_open = False
                    else:
                        request_open = False
                    continue
                transferred += len(part)
                if max_bytes is not None and transferred > max_bytes:
                    return
                (to_local if n == fd else to_upstream).extend(part)
            for n in writeable:
                buffer = to_upstream if n == fd else to_local
                try:
                    length = os.write(n, buffer)
                except BlockingIOError:
                    continue
                del buffer[:length]
    finally:
        for n, blocking in original.items():
            os.set_blocking(n, blocking)


def main(*, pending_authentication: bool = False, editor: bool = False) -> None:
    # Docker exec is deliberately run without a PTY and with the dedicated
    # reviewer identity; no forwarded host/port or shell input is accepted.
    uid = 1000 if editor else (1203 if pending_authentication else 1202)
    if (os.geteuid(), os.getegid()) != (uid, uid):
        raise SystemExit(2)
    try:
        with socket.create_connection(('127.0.0.1', 5443 if editor else REVIEW_PORT), timeout=3) as upstream:
            if editor:
                # Normal development transport only. Protected roles retain their existing bounds.
                copy_tls(0, 1, upstream, lifetime=None, max_bytes=None)
            else:
                copy_tls(0, 1, upstream)
    except OSError:
        raise SystemExit(2) from None


if __name__ == '__main__':
    import sys

    if sys.argv[1:] not in ([], ['pending-authentication'], ['editor']):
        raise SystemExit(2)
    main(pending_authentication=sys.argv[1:] == ['pending-authentication'], editor=sys.argv[1:] == ['editor'])
