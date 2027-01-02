"""Fixed same-container private-input courier for a qualified daemon exec stream.

Source-only transport primitive. It does not register providers, launch recovery,
select a container, or accept an arbitrary command. The owning installer still
has to independently qualify the exact container and current approval before
opening the direct, no-TTY exec pipe; the existing public stock frames must
never carry credential values.
"""

from __future__ import annotations

import os
import re
import select
import socket
import struct
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_installer_native_input as native

FOLDER = Path('/tmp/kaori-native-five-key-input')
SOCKET = FOLDER / native.SOCKET_NAME
PEER_UID = 1000
MAX_PROOF = 4096


def _deny():
    return ValueError('Protected private daemon input refused; preserve attempt')


def read_pipe_frame(stream, limit):
    """Bound all reads and retain private values in mutable buffers."""
    try:
        header = stream.read(4)
        if len(header) != 4:
            raise _deny()
        size = struct.unpack('!I', header)[0]
        if not 0 < size <= limit:
            raise _deny()
        value = bytearray(size)
        view = memoryview(value)
        done = 0
        while done < size:
            n = stream.readinto(view[done:])
            if not n:
                value[:] = b'\0' * len(value)
                raise _deny()
            done += n
        return value
    except Exception:
        raise _deny() from None


def write_pipe_frame(stream, value, limit):
    if not 0 < len(value) <= limit:
        raise _deny()
    for frame in (struct.pack('!I', len(value)), value):
        view = memoryview(frame)
        while view:
            n = stream.write(view)
            if type(n) is not int or not 0 < n <= len(view):
                raise _deny()
            view = view[n:]
    stream.flush()


def _socket_identity(path):
    return native._socket_identity(path)


def relay_input(conn, incoming, outgoing, path, identity):
    """Inside the selected private container, bind to its actual PID 1.

    Outbound pipe frames contain only the exact public request and fixed
    acknowledgements. The recovery value travels only inward to PID 1.
    """
    value = None
    try:
        def current():
            peer = native._peer(conn)
            if peer != native.Peer(1, PEER_UID, PEER_UID) or _socket_identity(path) != identity:
                raise _deny()

        current()
        request = bytes(native._read_frame(conn, native.MAX_REQUEST))
        if type(native._read_request(request)) is not native.FiveKeyInputRequest:
            raise _deny()
        current()
        write_pipe_frame(outgoing, request, native.MAX_REQUEST)
        proof = read_pipe_frame(incoming, MAX_PROOF)
        current()
        native._send_frame(conn, proof, MAX_PROOF)
        if native._read_frame(conn, 64) != b'proof-ok':
            raise _deny()
        current()
        write_pipe_frame(outgoing, b'proof-ok', 64)
        value = read_pipe_frame(incoming, native.MAX_VALUE)
        current()
        native._send_frame(conn, value, native.MAX_VALUE)
        if native._read_frame(conn, 64) != b'received':
            raise _deny()
        current()
        write_pipe_frame(outgoing, b'received', 64)
    except Exception:
        raise _deny() from None
    finally:
        if value is not None:
            value[:] = b'\0' * len(value)


def receive_input(conn, request, *, require_current, verify_server):
    """PID 1 authenticates the owner proof before accepting a private value."""
    value = None
    try:
        if type(request) is not native.FiveKeyInputRequest:
            raise _deny()
        peer = native._peer(conn)
        if peer.pid <= 1 or peer.uid != PEER_UID or peer.gid != PEER_UID:
            raise _deny()

        def current():
            require_current()
            if native._peer(conn) != peer:
                raise _deny()

        current()
        request_wire = native._wire(request)
        native._send_frame(conn, request_wire, native.MAX_REQUEST)
        proof = native._read_frame(conn, MAX_PROOF)
        current()
        if verify_server(request, bytes(proof)) != sha256(request_wire).hexdigest():
            raise _deny()
        native._send_frame(conn, b'proof-ok', 64)
        value = native._read_frame(conn, native.MAX_VALUE)
        current()
        native._send_frame(conn, b'received', 64)
        result, value = value, None
        return result
    except Exception:
        raise _deny() from None
    finally:
        if value is not None:
            value[:] = b'\0' * len(value)


def main():
    """Only callable inside the exact non-root job, via its fixed exec entry."""
    try:
        if len(sys.argv) != 1 or os.geteuid() != PEER_UID or os.getpid() <= 1 or sys.stdin.isatty() or sys.stdout.isatty():
            raise _deny()
        directory = native._directory(FOLDER)
        identity = _socket_identity(SOCKET)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(native.WINDOW)
            conn.connect(str(SOCKET))
            if native._directory(FOLDER) != directory:
                raise _deny()
            relay_input(conn, sys.stdin.buffer, sys.stdout.buffer, SOCKET, identity)
    except Exception:
        raise SystemExit('ABORT: protected private daemon input refused') from None



def exchange_input(incoming, outgoing, request, *, peer, current, qualify, collect, authenticate):
    """Host-owned direct exec pipe; only collect after the recipient confirms owner proof."""
    value = None
    try:
        current()
        offered = native._read_request(bytes(read_pipe_frame(incoming, native.MAX_REQUEST)))
        if type(offered) is not native.FiveKeyInputRequest or offered != request:
            raise _deny()
        qualify(peer, offered)
        current()
        proof = authenticate(offered)
        if type(proof) is not bytes:
            raise _deny()
        write_pipe_frame(outgoing, proof, MAX_PROOF)
        if read_pipe_frame(incoming, 64) != b'proof-ok':
            raise _deny()
        qualify(peer, offered)
        current()
        value = collect(offered)
        if type(value) is not bytearray or not 0 < len(value) <= native.MAX_VALUE:
            raise _deny()
        qualify(peer, offered)
        current()
        write_pipe_frame(outgoing, value, native.MAX_VALUE)
        if read_pipe_frame(incoming, 64) != b'received':
            raise _deny()
        current()
    except Exception:
        raise _deny() from None
    finally:
        if type(value) is bytearray:
            value[:] = b'\0' * len(value)


@dataclass(frozen=True, slots=True)
class DirectDaemonPeer:
    container: str
    image: str
    nonce: str
    lifecycle_ref: str


class _DeadlinePipe:
    """Use unbuffered I/O with a monotonic deadline, including partial reads."""

    def __init__(self, stream, deadline):
        self.fd, self.deadline = stream.fileno(), deadline

    def _ready(self, writing=False):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise _deny()
        r, w, _ = select.select([] if writing else [self.fd], [self.fd] if writing else [], [], remaining)
        if not (w if writing else r):
            raise _deny()

    def read(self, size):
        result = bytearray()
        while len(result) < size:
            self._ready()
            chunk = os.read(self.fd, size - len(result))
            if not chunk:
                break
            result.extend(chunk)
        return bytes(result)

    def readinto(self, view):
        self._ready()
        return os.readv(self.fd, [view])

    def write(self, value):
        self._ready(writing=True)
        return os.write(self.fd, value)

    def flush(self):
        pass


class DirectDaemonExecInput:
    """Constrained host channel for a previously independently qualified private child."""

    def __init__(self, *, context, peer, current, deadline):
        if (
            type(peer) is not DirectDaemonPeer
            or re.fullmatch(r'[a-f0-9]{64}', peer.container) is None
            or re.fullmatch(r'sha256:[a-f0-9]{64}', peer.image) is None
            or re.fullmatch(r'[a-f0-9]{64}', peer.nonce) is None
            or re.fullmatch(r'[a-f0-9]{64}', peer.lifecycle_ref) is None
            or re.fullmatch(r'[A-Za-z0-9_.-]+', context) is None
            or not callable(current)
            or deadline <= time.monotonic()
        ):
            raise _deny()
        self._context, self._peer, self._current, self._deadline = context, peer, current, deadline
        self._used = False

    def serve(self, request, qualify, collect, *, authenticate):
        if (self._used or type(request) is not native.FiveKeyInputRequest
                or request.lifecycle_ref != self._peer.lifecycle_ref or authenticate is None):
            raise _deny()
        self._used = True
        self._current()
        process = subprocess.Popen(
            ['docker', '--context', self._context, 'exec', '--interactive',
             '--user', '1000:1000', '--workdir', '/workspace/kaori', self._peer.container,
             'python', '-B', '-m', 'scripts.devcontainer.native_five_key_daemon_exec_transport'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
        )
        try:
            exchange_input(
                _DeadlinePipe(process.stdout, self._deadline),
                _DeadlinePipe(process.stdin, self._deadline),
                request, peer=self._peer, current=self._current,
                qualify=qualify, collect=collect, authenticate=authenticate,
            )
            process.stdin.close()
            if process.wait(timeout=min(5, max(.01, self._deadline-time.monotonic()))) != 0:
                raise _deny()
            if process.stdout.read(1):
                raise _deny()
            self._current()
        except Exception:
            raise _deny() from None
        finally:
            if not process.stdin.closed:
                process.stdin.close()
            process.stdout.close()
            if process.poll() is None:
                # Closing the exact private courier pipe is not killing the root holder.
                # A non-retired courier remains an uncertain failed attempt.
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    raise _deny() from None


def transport_mode(wsl_distro):
    if type(wsl_distro) is not str or (wsl_distro and re.fullmatch(r'[A-Za-z0-9_.-]+', wsl_distro) is None):
        raise _deny()
    return 'daemon-exec' if wsl_distro else 'unix-peer'


@contextmanager
def receiver(require_current):
    # The local socket is owned by the fixed private job PID 1. The external
    # stock operator is not a recipient of recovery values.
    if os.getpid() != 1 or os.geteuid() != PEER_UID or not callable(require_current):
        raise _deny()
    FOLDER.mkdir(mode=0o700)
    try:
        with native.NativeInputServer(FOLDER) as server:
            def take(request, *, verify_server):
                with server.seen_lock:
                    if request.request_nonce in server.seen:
                        raise _deny()
                    server.seen.add(request.request_nonce)
                require_current()
                server._current()
                conn, _ = server.listener.accept()
                with conn:
                    conn.settimeout(native.WINDOW)
                    def current():
                        require_current()
                        server._current()
                    return receive_input(conn, request, require_current=current, verify_server=verify_server)

            yield take
    finally:
        FOLDER.rmdir()


if __name__ == '__main__':
    main()
