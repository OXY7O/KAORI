"""One-shot public control transport for selected independent native workers.

Only signed public dispatch notifications cross the protected Unix socket.
Accepted is not completion. Actual enrollment and scope qualification are
external; the selected fixed service continues after accepted client
disconnect, and its durable evidence is read separately.
"""
from __future__ import annotations

import os
import re
import secrets
import socket
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_capture_owner as owner
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope

SOCKET='init-control.sock'
ACCEPTED='init-control.accepted.json'
COMMITTED='init-control.committed.json'
REFUSED='init-control.refused.json'
LIMIT=4096


def _deny():
    return ValueError('Native public control request refused; preserve target without retry')


@dataclass(frozen=True,slots=True)
class ControlBinding:
    role: str
    operation_ref: str
    attempt_sha256: str
    scope_sha256: str
    nonce: str
    control: custody.CustodyTarget
    dispatcher: owner.ProcessIdentity
    service: owner.ProcessIdentity
    client_pin: str
    server_pin: str
    service_enrollment_sha256: str
    issued: datetime
    expires: datetime


def _digest(binding,*,clock,qualify):
    if (
        type(binding) is not ControlBinding or binding.role not in {'capture-owner','completion-observer'}
        or any(not re.fullmatch(r'[a-f0-9]{64}',value) for value in (binding.operation_ref,binding.attempt_sha256,
            binding.scope_sha256,binding.client_pin,binding.server_pin,binding.service_enrollment_sha256))
        or not re.fullmatch(r'[a-f0-9]{32}',binding.nonce) or binding.client_pin==binding.server_pin
        or type(binding.control) is not custody.CustodyTarget
        or type(binding.dispatcher) is not owner.ProcessIdentity or type(binding.service) is not owner.ProcessIdentity
        or binding.dispatcher.pid==binding.service.pid
        or type(binding.issued) is not datetime or binding.issued.utcoffset()!=timedelta(0)
        or binding.expires!=binding.issued+timedelta(seconds=30) or qualify()!=binding
    ):
        raise _deny()
    now=clock()
    if type(now) is not datetime or now.utcoffset()!=timedelta(0) or not binding.issued<=now<binding.expires:
        raise _deny()
    fields={'role':binding.role,'operation_ref':binding.operation_ref,'attempt_sha256':binding.attempt_sha256,
        'scope_sha256':binding.scope_sha256,'nonce':binding.nonce,
        'control_path_sha256':sha256(os.fsencode(binding.control.directory)).hexdigest(),
        'control_identity':asdict(binding.control.directory_identity),'dispatcher':asdict(binding.dispatcher),
        'service':asdict(binding.service),'client_pin':binding.client_pin,'server_pin':binding.server_pin,
        'service_enrollment_sha256':binding.service_enrollment_sha256,
        'issued_at':binding.issued.isoformat(),'expires_at':binding.expires.isoformat()}
    return sha256(public.canonical(fields)).hexdigest()


def _payload(action,digest,challenge=None):
    return {'schema':'kaori.native_init_control.v1','action':action,'binding_sha256':digest,
        **({'challenge':challenge} if challenge is not None else {}),**public.FLAGS}


def _signed(payload,sign,pin):
    signature=sign(public.canonical(payload))
    if type(signature) is not bytes or len(signature)!=64:
        raise _deny()
    wire=public.canonical({'payload':payload,'signature':signature.hex()})
    if _verify_envelope(wire,bytes.fromhex(pin))!=payload:
        raise _deny()
    return wire


def _verify(wire,pin,payload):
    if _verify_envelope(bytes(wire),bytes.fromhex(pin))!=payload:
        raise _deny()


def _identity(state,binding,path,folder_identity,socket_identity,conn,expected,local):
    custody._external_current(state,binding.control)
    if (
        native._directory(binding.control.directory)!=folder_identity or native._socket_identity(path)!=socket_identity
        or owner.observe_process(os.getpid())!=local
        or native._peer(conn).pid!=expected.pid or owner.observe_process(expected.pid)!=expected
    ):
        raise _deny()


class ControlServer:
    def __init__(self,state,binding,*,clock,qualify,sign):
        self.state,self.binding,self.clock,self.qualify,self.sign=state,binding,clock,qualify,sign
        if owner.observe_process(os.getpid())!=binding.service:
            raise _deny()
        custody._external_current(state,binding.control)
        folder=binding.control.directory
        self.path=folder/SOCKET
        self.folder_identity=native._directory(folder)
        self.listener=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            with custody._locked_external(state,binding.control) as fd:
                if os.listdir(fd):
                    raise _deny()
                self.listener.bind(str(self.path))
                self.path.chmod(0o600)
                self.socket_identity=native._socket_identity(self.path)
            self.listener.listen(1)
            self.listener.settimeout(10)
        except BaseException:
            self.listener.close()
            raise
        self.used=False

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.listener.close()
        if native._directory(self.binding.control.directory)==self.folder_identity and native._socket_identity(self.path)==self.socket_identity:
            self.path.unlink()

    def serve(self,job):
        if self.used or not callable(job):
            raise _deny()
        self.used=True
        binding=self.binding
        accepted=None
        published=False
        started=False
        try:
            conn,_=self.listener.accept()
            with conn:
                conn.settimeout(10)
                def current():
                    _identity(self.state,binding,self.path,self.folder_identity,self.socket_identity,conn,binding.dispatcher,binding.service)
                    return _digest(binding,clock=self.clock,qualify=self.qualify)
                digest=current()
                _verify(native._read_frame(conn,LIMIT),binding.client_pin,_payload('offer',digest))
                current()
                challenge=secrets.token_hex(16)
                proof=_signed(_payload('challenge',digest,challenge),self.sign,binding.server_pin)
                current()
                native._send_frame(conn,proof,LIMIT)
                _verify(native._read_frame(conn,LIMIT),binding.client_pin,_payload('authorize',digest,challenge))
                current()
                accepted=public.canonical(_payload('accepted',digest,challenge))
                committed=_committed(digest,accepted)
                with custody._locked_external(self.state,binding.control) as fd:
                    if set(os.listdir(fd))!={SOCKET}:
                        raise _deny()
                    published=True
                    delivery._create(fd,ACCEPTED,accepted)
                proof=_signed(_payload('accepted',digest,challenge),self.sign,binding.server_pin)
                current()
                with custody._locked_external(self.state,binding.control) as fd:
                    if set(os.listdir(fd))!={SOCKET,ACCEPTED} or delivery._read(fd,ACCEPTED)!=accepted:
                        raise _deny()
                    delivery._create(fd,COMMITTED,committed)
                current()
                native._send_frame(conn,proof,LIMIT)
                # Sending can block and its result is not native authority.
                current()
                with custody._locked_external(self.state,binding.control) as fd:
                    if (set(os.listdir(fd))!={SOCKET,ACCEPTED,COMMITTED}
                            or delivery._read(fd,ACCEPTED)!=accepted or delivery._read(fd,COMMITTED)!=committed):
                        raise _deny()
                _identity(self.state,binding,self.path,self.folder_identity,self.socket_identity,conn,binding.dispatcher,binding.service)
                now=self.clock()
                if type(now) is not datetime or now.utcoffset()!=timedelta(0) or not binding.issued<=now<binding.expires:
                    raise _deny()
            started=True
            # Independent fixed job; no completion carried by this socket.
            return job()
        except BaseException:
            if published and not started:
                _refuse(self.state,binding,digest,accepted)
            raise


def _committed(digest,accepted):
    return public.canonical({'schema':'kaori.native_init_control.committed.v1',
        'binding_sha256':digest,'accepted_sha256':sha256(accepted).hexdigest(),**public.FLAGS})


def _refuse(state,binding,digest,accepted):
    raw=public.canonical({'schema':'kaori.native_init_control.refused.v1',
        'binding_sha256':digest,'expected_accepted_sha256':sha256(accepted).hexdigest(),**public.FLAGS})
    with custody._locked_external(state,binding.control) as fd:
        if REFUSED not in os.listdir(fd):
            delivery._create(fd,REFUSED,raw)
        if delivery._read(fd,REFUSED)!=raw:
            raise _deny()


def request_control(state,binding,*,clock,qualify,sign):
    path=binding.control.directory/SOCKET
    folder_identity=native._directory(binding.control.directory)
    socket_identity=native._socket_identity(path)
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
        conn.settimeout(10)
        conn.connect(str(path))
        def current():
            _identity(state,binding,path,folder_identity,socket_identity,conn,binding.service,binding.dispatcher)
            return _digest(binding,clock=clock,qualify=qualify)
        digest=current()
        native._send_frame(conn,_signed(_payload('offer',digest),sign,binding.client_pin),LIMIT)
        proof=_verify_envelope(bytes(native._read_frame(conn,LIMIT)),bytes.fromhex(binding.server_pin))
        challenge=proof.get('challenge')
        if not re.fullmatch(r'[a-f0-9]{32}',challenge or '') or proof!=_payload('challenge',digest,challenge):
            raise _deny()
        current()
        native._send_frame(conn,_signed(_payload('authorize',digest,challenge),sign,binding.client_pin),LIMIT)
        _verify(native._read_frame(conn,LIMIT),binding.server_pin,_payload('accepted',digest,challenge))
        # Durable accepted marker, not job result. Service may already exit.
        with custody._locked_external(state,binding.control) as fd:
            accepted=public.canonical(_payload('accepted',digest,challenge))
            if (set(os.listdir(fd)) not in ({SOCKET,ACCEPTED,COMMITTED},{ACCEPTED,COMMITTED})
                    or delivery._read(fd,ACCEPTED)!=accepted or delivery._read(fd,COMMITTED)!=_committed(digest,accepted)):
                raise _deny()
        return sha256(accepted).hexdigest()
