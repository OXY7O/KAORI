"""One-use typed local IPC for protected fresh installer input.

Linux AF_UNIX only; no secret files, TCP service, subprocess arguments,
environment variables, generic terminal automation or credential logging.
A live caller must supply an independent exact operator-peer qualification;
same UID alone is not authority. Unsupported peer/mount boundaries refuse.
"""
from __future__ import annotations

import json
import os
import re
import socket
import stat
import struct
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer.fresh_native_custody_exchange import _time, _verify_envelope

SOCKET_NAME = 'credential.sock'
MAX_REQUEST = 1024
MAX_VALUE = 1024
WINDOW = 300
KINDS = frozenset({'admin-password', 'recovery-password', 'recovery-proof-password', 'custodian-share', 'custodian-delivery'})
STEPS = (
    *(('initial-custody', 'custodian-delivery', n) for n in range(1,6)),
    ('administrator', 'admin-password', 0),
    ('recovery-enrollment', 'recovery-password', 0),
    *(('pre-retirement-proof', 'custodian-share', n) for n in range(1,4)),
    ('pre-retirement-proof', 'recovery-proof-password', 0),
    *(('post-retirement-proof', 'custodian-share', n) for n in range(1,4)),
    ('post-retirement-proof', 'recovery-proof-password', 0),
)


def _deny():
    return ValueError('Protected native installer input refused; preserve target')


@dataclass(frozen=True, slots=True, repr=False)
class Request:
    project: str
    source: str
    session_nonce: str
    request_nonce: str
    kind: str
    ordinal: int
    sequence: int = 0  # zero reserved for isolated synthetic fixtures


FIVE_KEY_STEPS = (
    ('custodian-share', 1),
    ('custodian-share', 2),
    ('custodian-share', 3),
    ('recovery-proof-password', 0),
)


@dataclass(frozen=True, slots=True, repr=False)
class FiveKeyInputRequest:
    # Existing approved Development transition, deliberately not a fresh
    # installation sequence or a fixture-only sequence-zero request.
    project: str
    source: str
    session_nonce: str
    request_nonce: str
    kind: str
    ordinal: int
    sequence: int
    scope_fingerprint: str
    offer_fingerprint: str
    lifecycle_ref: str


@dataclass(frozen=True, slots=True)
class Peer:
    pid: int
    uid: int
    gid: int


def _wire(request):
    if type(request) is FiveKeyInputRequest:
        if (
            re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', request.project) is None
            or re.fullmatch(r'[a-f0-9]{40}', request.source) is None
            or any(
                re.fullmatch(r'[a-f0-9]{64}', v) is None
                for v in (
                    request.scope_fingerprint,
                    request.offer_fingerprint,
                    request.lifecycle_ref,
                )
            )
            or request.session_nonce != request.lifecycle_ref[:32]
            or re.fullmatch(r'[a-f0-9]{32}', request.request_nonce) is None
            or request.request_nonce == request.session_nonce
            or type(request.sequence) is not int
            or not 1 <= request.sequence <= len(FIVE_KEY_STEPS)
            or type(request.ordinal) is not int
            or FIVE_KEY_STEPS[request.sequence - 1] != (request.kind, request.ordinal)
        ):
            raise _deny()
        return public.canonical({'schema': 'kaori.native_five_key_input.request.v1', **asdict(request)})
    if (
        type(request) is not Request
        or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}',request.project) is None
        or re.fullmatch(r'[a-f0-9]{40}',request.source) is None
        or re.fullmatch(r'[a-f0-9]{32}',request.session_nonce) is None
        or re.fullmatch(r'[a-f0-9]{32}',request.request_nonce) is None
        or request.request_nonce==request.session_nonce
        or request.kind not in KINDS or type(request.ordinal) is not int
        or (request.kind=='custodian-share' and request.ordinal not in (1,2,3))
        or (request.kind=='custodian-delivery' and request.ordinal not in (1,2,3,4,5))
        or (request.kind not in {'custodian-share','custodian-delivery'} and request.ordinal!=0)
        or type(request.sequence) is not int or not 0<=request.sequence<=len(STEPS)
        or (request.sequence and STEPS[request.sequence-1][1:]!=(request.kind,request.ordinal))
    ):
        raise _deny()
    return public.canonical({'schema':'kaori.native_fresh_input.request.v1',**asdict(request)})


def _read_request(raw):
    data = json.loads(raw)
    schema = data.pop('schema', None)
    if schema == 'kaori.native_fresh_input.request.v1':
        request = Request(**data)
    elif schema == 'kaori.native_five_key_input.request.v1':
        request = FiveKeyInputRequest(**data)
    else:
        raise _deny()
    if _wire(request) != raw:
        raise _deny()
    return request


def server_proof_payload(request, now):
    if type(now) is not datetime or now.utcoffset() != timedelta(0):
        raise _deny()
    return {
        'schema':'kaori.native_fresh_input.host_proof.v1',
        'request_sha256':sha256(_wire(request)).hexdigest(),
        'issued_at':now.isoformat(),
        'expires_at':(now+timedelta(seconds=30)).isoformat(),
        **public.FLAGS,
    }


def verify_server_proof(wire, pin, request, now):
    try:
        value=_verify_envelope(wire,pin)
        issued=_time(value['issued_at'])
        if (type(now) is not datetime or now.utcoffset()!=timedelta(0)
                or not issued<=now<issued+timedelta(seconds=30)
                or server_proof_payload(request,issued)!=value):
            raise _deny()
        return value['request_sha256']
    except Exception:
        raise _deny() from None


def _read_frame(sock, limit):
    def read(n):
        result=bytearray(n)
        view=memoryview(result)
        done=0
        while done<n:
            length=sock.recv_into(view[done:])
            if length==0:
                raise _deny()
            done+=length
        return result
    size=struct.unpack('!I', read(4))[0]
    if not 0<size<=limit:
        raise _deny()
    return read(size)


def _send_frame(sock, value, limit):
    if not 0<len(value)<=limit:
        raise _deny()
    sock.sendall(struct.pack('!I',len(value)))
    sock.sendall(value)


def _directory(folder):
    if folder.resolve(strict=True)!=folder:
        raise _deny()
    info=folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o700:
        raise _deny()
    return info.st_dev,info.st_ino


def _socket_identity(path):
    info=path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o600:
        raise _deny()
    return info.st_dev,info.st_ino


def _peer(sock, *, outside=False):
    raw=sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize('3i'))
    peer=Peer(*struct.unpack('3i',raw))
    if peer.pid<0 or (peer.pid==0 and not outside) or peer.uid!=os.getuid():
        raise _deny()
    return peer


class NativeInputServer:
    def __init__(self, folder: Path):
        self.folder=folder
        self.path=folder/SOCKET_NAME
        self.seen=set()
        self.seen_lock=threading.Lock()
        self.dir_identity=_directory(folder)
        self.listener=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            if os.path.lexists(self.path):
                raise _deny()
            self.listener.bind(str(self.path))
            self.path.chmod(0o600)
            self.socket_identity=_socket_identity(self.path)
            self.listener.listen(1)
            self.listener.settimeout(WINDOW)
        except Exception:
            self.listener.close()
            raise _deny() from None

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.listener.close()
        if _directory(self.folder)==self.dir_identity and _socket_identity(self.path)==self.socket_identity:
            self.path.unlink()

    def _current(self):
        if _directory(self.folder)!=self.dir_identity or _socket_identity(self.path)!=self.socket_identity:
            raise _deny()

    def serve(self, expected, qualify, collect, *, authenticate=None):
        if expected.kind == 'custodian-delivery' or (expected.sequence != 0 and authenticate is None):
            raise _deny()
        self._serve(expected,qualify,collect,authenticate=authenticate,delivery=False)

    def serve_delivery(self, expected, qualify, review, *, authenticate):
        if expected.kind != 'custodian-delivery' or authenticate is None:
            raise _deny()
        self._serve(expected,qualify,review,authenticate=authenticate,delivery=True)

    def _serve(self, expected, qualify, callback, *, authenticate, delivery):
        """Handle one exact request. A failed attempt never reopens its nonce."""
        value=None
        try:
            expected_wire=_wire(expected)
            with self.seen_lock:
                if expected.request_nonce in self.seen:
                    raise _deny()
                self.seen.add(expected.request_nonce)
            self._current()
            conn,_=self.listener.accept()
            with conn:
                conn.settimeout(5)
                peer=_peer(conn)
                offered=_read_request(bytes(_read_frame(conn,MAX_REQUEST)))
                if offered!=expected or _wire(offered)!=expected_wire:
                    raise _deny()
                qualify(peer,offered)
                self._current()
                # Host PID is not visible inside a separate container PID namespace.
                # The native producer verifies signed owner identity before it
                # acknowledges readiness; the local marker is fixture-only.
                proof=authenticate(offered) if authenticate is not None else b'local-fixture-peer'
                if type(proof) is not bytes:
                    raise _deny()
                _send_frame(conn,proof,4096)
                if _read_frame(conn,64)!=b'proof-ok':
                    raise _deny()
                conn.settimeout(WINDOW)
                if delivery:
                    value=_read_frame(conn,MAX_VALUE)
                    if re.fullmatch(rb'[A-Za-z0-9+/=]+',value) is None or callback(offered,value) is not True:
                        raise _deny()
                else:
                    value=callback(offered)
                    if type(value) is not bytearray or not 1<=len(value)<=MAX_VALUE:
                        raise _deny()
                self._current()
                if _peer(conn)!=peer:
                    raise _deny()
                qualify(peer,offered)
                _send_frame(conn,b'acknowledged' if delivery else value,MAX_VALUE)
        except Exception:
            raise _deny() from None
        finally:
            if type(value) is bytearray:
                value[:]=b'\0'*len(value)


@contextmanager
def _connect(folder: Path, request: Request, *, verify_server):
    try:
        directory=_directory(folder)
        path=folder/SOCKET_NAME
        identity=_socket_identity(path)
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
            conn.settimeout(WINDOW)
            conn.connect(str(path))
            peer=_peer(conn,outside=True)
            if peer.pid==0 and verify_server is None:
                raise _deny()
            if _directory(folder)!=directory or _socket_identity(path)!=identity:
                raise _deny()
            wire=_wire(request)
            _send_frame(conn,wire,MAX_REQUEST)
            proof=bytes(_read_frame(conn,4096))
            if verify_server is None:
                if peer.pid<=0 or proof!=b'local-fixture-peer':
                    raise _deny()
            elif verify_server(request,proof)!=sha256(wire).hexdigest():
                raise _deny()
            _send_frame(conn,b'proof-ok',64)
            yield conn
    except Exception:
        raise _deny() from None


def native_input(folder: Path, request: Request, *, verify_server=None) -> bytearray:
    if request.kind == 'custodian-delivery' or (request.sequence != 0 and verify_server is None):
        raise _deny()
    with _connect(folder,request,verify_server=verify_server) as conn:
        return _read_frame(conn,MAX_VALUE)


def native_deliver(folder: Path, request: Request, share: bytearray, *, verify_server) -> bool:
    if (request.kind != 'custodian-delivery' or verify_server is None
            or type(share) is not bytearray or not 1<=len(share)<=MAX_VALUE
            or re.fullmatch(rb'[A-Za-z0-9+/=]+',share) is None):
        raise _deny()
    with _connect(folder,request,verify_server=verify_server) as conn:
        _send_frame(conn,share,MAX_VALUE)
        if _read_frame(conn,64)!=b'acknowledged':
            raise _deny()
        return True
