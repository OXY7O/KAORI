"""One-shot independently authenticated local AF_UNIX native recipient sink.

Only bounded ephemeral material traverses the qualified socket. Both peers
must be independently enrolled and qualified for this exact short-lived
installer/slot/recipient scope. Public v2 commit is signed and verified;
no browser plaintext rendering, TCP listener or manual terminal fallback.
"""
from __future__ import annotations

import base64
import os
import re
import secrets
import socket
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_external_decrypt as decrypt
from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_protected_sink as sink
from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope

SOCKET='encrypted-recipient.sock'
PUBLIC_LIMIT=16384


def _deny():
    return ValueError('Authenticated native sink transport unqualified; preserve target and custody')


@dataclass(frozen=True,slots=True)
class TransportBinding:
    scope_sha256: str
    peer_receipt_sha256: str
    session_nonce: str
    slot: int
    challenge_sha256: str
    ciphertext_sha256: str
    sink_ref: str
    nonce: str
    server_pin: str
    client_pin: str
    issued: datetime
    expires: datetime
    purpose: str="unseal-share"


@dataclass(frozen=True,slots=True)
class RootConsumer:
    perform: object
    qualify_completion: object


def _binding(value,peer,clock,qualify_binding):
    from scripts.devcontainer import fresh_native_root_sink as root

    req=peer.request
    if (
        type(value) is not TransportBinding
        or value.purpose not in {"unseal-share","initial-root"}
        or (value.purpose=="unseal-share" and type(peer) is not sink.SinkPeer)
        or (value.purpose=="initial-root" and type(peer) is not root.RootPeer)
        or (value.scope_sha256,value.peer_receipt_sha256,value.session_nonce,value.slot,value.challenge_sha256,
            value.ciphertext_sha256,value.sink_ref,value.issued,value.expires)!=(
            peer.scope_sha256,peer.peer_receipt_sha256,req.session_nonce,req.slot,req.challenge_sha256,
            req.ciphertext_sha256,req.sink_ref,req.issued,req.expires)
        or not re.fullmatch(r'[a-f0-9]{32}',value.nonce)
        or value.server_pin==value.client_pin
        or any(not re.fullmatch(r'[a-f0-9]{64}',x) for x in (
            value.scope_sha256,value.peer_receipt_sha256,value.challenge_sha256,value.ciphertext_sha256,
            value.sink_ref,value.server_pin,value.client_pin))
        or not re.fullmatch(r'[a-f0-9]{32}',value.session_nonce)
        or type(value.slot) is not int
        or (value.purpose=="unseal-share" and value.slot not in req.quorum)
        or (value.purpose=="initial-root" and (value.slot!=6 or value.client_pin!=peer.owner.key_pin))
        or type(value.issued) is not datetime or value.issued.utcoffset()!=timedelta(0)
        or value.expires!=value.issued+decrypt.WINDOW
        or qualify_binding()!=value
    ):
        raise _deny()
    now=clock()
    if type(now) is not datetime or now.utcoffset()!=timedelta(0) or not value.issued<=now<value.expires:
        raise _deny()
    raw=asdict(value)
    raw['issued']=value.issued.isoformat()
    raw['expires']=value.expires.isoformat()
    return sha256(public.canonical(raw)).hexdigest()


def _payload(action,digest,**fields):
    return {'schema':'kaori.native_sink_transport.v1','action':action,'binding_sha256':digest,**fields,**public.FLAGS}


def _signed(payload,sign,pin):
    signature=sign(public.canonical(payload))
    if type(signature) is not bytes or len(signature)!=64:
        raise _deny()
    wire=public.canonical({'payload':payload,'signature':signature.hex()})
    if _verify_envelope(wire,bytes.fromhex(pin))!=payload:
        raise _deny()
    return wire


def _verify(wire,pin,expected):
    if _verify_envelope(wire,bytes.fromhex(pin))!=expected:
        raise _deny()


def _delivery(peer):
    req=peer.request
    return decrypt.DecryptDelivery(req.challenge_sha256,req.sink_ref,req.slot)


def _commit_payload(digest,commit):
    return _payload('external-committed',digest,
        claim=base64.b64encode(commit.claim).decode('ascii'),
        pending=base64.b64encode(commit.pending).decode('ascii'),
        committed=base64.b64encode(commit.committed).decode('ascii'))


def read_external_commit(req):
    """Read exact external v2 durable record, not caller-provided signed bytes."""
    try:
        name=f'fresh-decrypt-{req.session_nonce}-{req.slot}.claim'
        if (
            type(req) is not decrypt.DecryptRequest
            or not re.fullmatch(r'[a-f0-9]{32}',req.session_nonce)
            or type(req.slot) is not int or not 1<=req.slot<=6
            or custody.observe_directory(req.claim_directory)!=req.claim_identity
        ):
            raise _deny()
        with delivery._locked(req.claim_directory) as fd:
            info=os.fstat(fd)
            if (info.st_dev,info.st_ino)!=(req.claim_identity.device,req.claim_identity.inode):
                raise _deny()
            commit=sink.DecryptCommit(delivery._read(fd,name),delivery._read(fd,name+'.delivery-pending'),
                delivery._read(fd,name+'.delivered'))
            sink.verify_commit(req,commit)
            if custody.observe_directory(req.claim_directory)!=req.claim_identity:
                raise _deny()
        return commit
    except Exception:
        raise _deny() from None


class VerifiedCommitSource:
    """Authenticated external record source, reverified on each native read."""
    def __init__(self,binding,peer,*,clock,qualify_binding,qualify_commit):
        if not callable(qualify_commit):
            raise _deny()
        self.binding,self.peer,self.clock,self.qualify_binding=binding,peer,clock,qualify_binding
        self.qualify_commit=qualify_commit
        self._wire=self._commit=None

    def accept(self,wire):
        if self._wire is not None:
            raise _deny()
        digest=_binding(self.binding,self.peer,self.clock,self.qualify_binding)
        value=_verify_envelope(wire,bytes.fromhex(self.binding.client_pin))
        commit=sink.DecryptCommit(*(base64.b64decode(value[key],validate=True) for key in ('claim','pending','committed')))
        if value!=_commit_payload(digest,commit):
            raise _deny()
        sink.verify_commit(self.peer.request,commit)
        if self.qualify_commit(self.peer.request)!=commit:
            raise _deny()
        _binding(self.binding,self.peer,self.clock,self.qualify_binding)
        self._wire,self._commit=wire,commit

    def read(self,req):
        if req!=self.peer.request or self._wire is None or self._commit is None:
            raise _deny()
        digest=_binding(self.binding,self.peer,self.clock,self.qualify_binding)
        _verify(self._wire,self.binding.client_pin,_commit_payload(digest,self._commit))
        sink.verify_commit(req,self._commit)
        if self.qualify_commit(req)!=self._commit:
            raise _deny()
        _binding(self.binding,self.peer,self.clock,self.qualify_binding)
        return self._commit


class SelectedCommitSource:
    """One active immutable signed commit source for a sequential native quorum."""
    def __init__(self,scope):
        from scripts.devcontainer import fresh_native_unseal_quorum as quorum

        if type(scope) is not quorum.UnsealScope:
            raise _deny()
        self.scope=scope
        self._source=None
        self._completed=[]
        self._failed=False

    def select(self,source):
        if (self._failed or self._source is not None or type(source) is not VerifiedCommitSource
                or len(self._completed)>=len(self.scope.quorum)
                or source.peer.request.slot!=self.scope.quorum[len(self._completed)]
                or source.peer.scope_sha256!=sha256(public.canonical(asdict(self.scope))).hexdigest()):
            raise _deny()
        self._source=source

    def current(self,source):
        if self._failed or self._source is not source:
            raise _deny()
        return source

    def read(self,req):
        if self._failed or self._source is None:
            raise _deny()
        return self._source.read(req)

    def finish(self,source):
        self.current(source)
        self.read(source.peer.request)
        self._completed.append(source.peer.request.slot)
        self._source=None

    def abort(self):
        self._failed=True
        self._source=None


class SinkServer:
    def __init__(self,directory,binding,peer,protected,controller,source,*,clock,qualify_binding,qualify_transport_peer,sign,selected_source=None):
        from scripts.devcontainer import fresh_native_root_sink as root
        from scripts.devcontainer import fresh_native_unseal_quorum as quorum

        exact_source=protected.qualify_commit==source.read
        if selected_source is not None:
            exact_source=(binding.purpose=="unseal-share" and type(selected_source) is SelectedCommitSource
                and selected_source.scope==controller.scope and selected_source.current(source) is source
                and protected.qualify_commit==selected_source.read)
        if (
            not exact_source or source.binding!=binding or source.peer!=peer
            or (binding.purpose=="unseal-share" and (type(protected) is not sink.ProtectedUnsealSink or type(controller) is not quorum.NativeUnsealQuorum))
            or (binding.purpose=="initial-root" and (type(protected) is not root.ProtectedRootSink or type(controller) is not RootConsumer
                or protected.qualify_accepted_commit!=source.qualify_commit))
        ):
            raise _deny()
        self.folder,self.path=directory,directory/SOCKET
        self.binding,self.peer,self.protected,self.controller,self.source=binding,peer,protected,controller,source
        self.clock,self.qualify_binding,self.qualify_transport_peer,self.sign=clock,qualify_binding,qualify_transport_peer,sign
        self._used=False
        self._dir=native._directory(directory)
        self.listener=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            if os.path.lexists(self.path):
                raise _deny()
            self.listener.bind(str(self.path))
            self.path.chmod(0o600)
            self._socket=native._socket_identity(self.path)
            self.listener.listen(1)
            self.listener.settimeout(10)
        except Exception:
            self.listener.close()
            raise _deny() from None

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.listener.close()
        if native._directory(self.folder)==self._dir and native._socket_identity(self.path)==self._socket:
            self.path.unlink()

    def _current(self,conn,expected):
        if (
            native._directory(self.folder)!=self._dir or native._socket_identity(self.path)!=self._socket
            or native._peer(conn)!=expected or self.qualify_transport_peer(expected)!=expected
        ):
            raise _deny()
        return _binding(self.binding,self.peer,self.clock,self.qualify_binding)

    def serve(self):
        value=None
        try:
            if self._used:
                raise _deny()
            self._used=True
            conn,_=self.listener.accept()
            with conn:
                conn.settimeout(10)
                actual=native._peer(conn)
                digest=self._current(conn,actual)
                offer=bytes(native._read_frame(conn,PUBLIC_LIMIT))
                _verify(offer,self.binding.client_pin,_payload('offer',digest))
                self._current(conn,actual)
                server_nonce=secrets.token_hex(16)
                proof=_signed(_payload('ready',digest,server_nonce=server_nonce),self.sign,self.binding.server_pin)
                self._current(conn,actual)
                native._send_frame(conn,proof,PUBLIC_LIMIT)
                authorization=bytes(native._read_frame(conn,PUBLIC_LIMIT))
                self._current(conn,actual)
                _verify(authorization,self.binding.client_pin,_payload('authorize-material',digest,server_nonce=server_nonce))
                proof=_signed(_payload('authorized',digest,server_nonce=server_nonce),self.sign,self.binding.server_pin)
                self._current(conn,actual)
                native._send_frame(conn,proof,PUBLIC_LIMIT)
                value=native._read_frame(conn,decrypt.MAX_MATERIAL)
                self._current(conn,actual)
                result=self.protected.stage(self.peer,value)
                if result!=_delivery(self.peer):
                    raise _deny()
                value[:]=b'\0'*len(value)
                self._current(conn,actual)
                proof=_signed(_payload('staged',digest,delivery=asdict(result)),self.sign,self.binding.server_pin)
                self._current(conn,actual)
                native._send_frame(conn,proof,PUBLIC_LIMIT)
                commit=bytes(native._read_frame(conn,PUBLIC_LIMIT))
                self._current(conn,actual)
                self.source.accept(commit)
                self._current(conn,actual)
                if self.binding.purpose=='initial-root':
                    accepted=self.protected.accept()
                    result=_payload('root-accepted',digest,accepted_sha256=accepted)
                else:
                    observed=self.protected.consume(self.controller)
                    result=_payload('native-observed',digest,observation=asdict(observed))
                self._current(conn,actual)
                proof=_signed(result,self.sign,self.binding.server_pin)
                self._current(conn,actual)
                native._send_frame(conn,proof,PUBLIC_LIMIT)
            if self.binding.purpose=='initial-root':
                # Transport is closed before the interactive native lifecycle.
                # Acceptance is not retirement evidence; observe durable completion separately.
                self.protected.consume_accepted(perform=self.controller.perform,qualify_completion=self.controller.qualify_completion)
        except BaseException as exc:
            self.protected.abort()
            if not isinstance(exc,Exception):
                raise
            raise _deny() from None
        finally:
            if type(value) is bytearray:
                value[:]=b'\0'*len(value)


class SinkClient:
    def __init__(self,directory,binding,peer,*,clock,qualify_binding,qualify_transport_peer,sign):
        self.folder,self.path=directory,directory/SOCKET
        self.binding,self.peer,self.clock,self.qualify_binding=binding,peer,clock,qualify_binding
        self.qualify_transport_peer,self.sign=qualify_transport_peer,sign
        self._dir=native._directory(directory)
        self._socket=native._socket_identity(self.path)
        self.conn=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self._staged=None
        self._finished=False

    def _current(self):
        if (
            native._directory(self.folder)!=self._dir or native._socket_identity(self.path)!=self._socket
            or native._peer(self.conn)!=self._actual or self.qualify_transport_peer(self._actual)!=self._actual
        ):
            raise _deny()
        return _binding(self.binding,self.peer,self.clock,self.qualify_binding)

    def __enter__(self):
        try:
            self.conn.settimeout(10)
            self.conn.connect(str(self.path))
            self._actual=native._peer(self.conn)
            digest=self._current()
            proof=_signed(_payload('offer',digest),self.sign,self.binding.client_pin)
            self._current()
            native._send_frame(self.conn,proof,PUBLIC_LIMIT)
            ready=bytes(native._read_frame(self.conn,PUBLIC_LIMIT))
            payload=_verify_envelope(ready,bytes.fromhex(self.binding.server_pin))
            nonce=payload.get('server_nonce')
            if not re.fullmatch(r'[a-f0-9]{32}',nonce or '') or payload!=_payload('ready',digest,server_nonce=nonce):
                raise _deny()
            self._current()
            authorization=_signed(_payload('authorize-material',digest,server_nonce=nonce),self.sign,self.binding.client_pin)
            self._current()
            native._send_frame(self.conn,authorization,PUBLIC_LIMIT)
            _verify(bytes(native._read_frame(self.conn,PUBLIC_LIMIT)),self.binding.server_pin,
                _payload('authorized',digest,server_nonce=nonce))
            self._current()
            return self
        except Exception:
            self.conn.close()
            raise _deny() from None

    def __exit__(self,*_):
        self.conn.close()

    def deliver(self,req,material):
        try:
            if req!=self.peer.request or self._staged is not None or self._finished or type(material) is not bytearray:
                raise _deny()
            digest=self._current()
            native._send_frame(self.conn,material,decrypt.MAX_MATERIAL)
            proof=bytes(native._read_frame(self.conn,PUBLIC_LIMIT))
            result=_delivery(self.peer)
            _verify(proof,self.binding.server_pin,_payload('staged',digest,delivery=asdict(result)))
            self._current()
            self._staged=proof
            return result
        except Exception:
            self._finished=True
            raise _deny() from None

    def qualify_delivery(self,req):
        if req!=self.peer.request or self._staged is None or self._finished:
            raise _deny()
        digest=self._current()
        result=_delivery(self.peer)
        _verify(self._staged,self.binding.server_pin,_payload('staged',digest,delivery=asdict(result)))
        self._current()
        return result

    def commit(self,commit):
        if self.binding.purpose!='unseal-share':
            raise _deny()
        value,digest=self._commit(commit)
        if value!=_payload('native-observed',digest,observation=value['observation']):
            raise _deny()
        observation=value['observation']
        # Final signed response is readback, not cluster admission.
        if type(observation) is not dict or type(observation.get('sealed')) is not bool or type(observation.get('progress')) is not int:
            raise _deny()
        return observation

    def commit_root(self,commit):
        if self.binding.purpose!='initial-root':
            raise _deny()
        value,digest=self._commit(commit)
        accepted=value.get('accepted_sha256')
        if not isinstance(accepted,str) or not re.fullmatch(r'[a-f0-9]{64}',accepted) or value!=_payload('root-accepted',digest,accepted_sha256=accepted):
            raise _deny()
        return {'accepted_sha256':accepted}

    def _commit(self,commit):
        try:
            self.qualify_delivery(self.peer.request)
            digest=self._current()
            sink.verify_commit(self.peer.request,commit)
            if read_external_commit(self.peer.request)!=commit:
                raise _deny()
            proof=_signed(_commit_payload(digest,commit),self.sign,self.binding.client_pin)
            self._current()
            if read_external_commit(self.peer.request)!=commit:
                raise _deny()
            self._current()
            self._finished=True
            native._send_frame(self.conn,proof,PUBLIC_LIMIT)
            if self.binding.purpose=='unseal-share':
                remaining=(self.binding.expires-self.clock()).total_seconds()
                if remaining<=0:
                    raise _deny()
                self.conn.settimeout(min(remaining,decrypt.WINDOW.total_seconds()))
            value=_verify_envelope(bytes(native._read_frame(self.conn,PUBLIC_LIMIT)),bytes.fromhex(self.binding.server_pin))
            self._current()
            return value,digest
        except Exception:
            self._finished=True
            raise _deny() from None
