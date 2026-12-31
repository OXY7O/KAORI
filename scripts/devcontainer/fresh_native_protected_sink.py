"""Native one-recipient memory sink and independent decrypt commit bridge.

No stock activation or unauthenticated remote transport. The selected
controller must independently authenticate the ingress peer, recipient and
exact request and read the committed external receipt over its protected
channel. Stage acknowledgement alone never admits native unseal.
"""
from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_external_decrypt as decrypt
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_unseal_quorum as quorum

PENDING='fresh-native-sink.pending.json'
ACCEPTED='fresh-native-sink.accepted.json'


def _deny():
    return ValueError('Native recipient sink unqualified; preserve target and pending custody without retry')


@dataclass(frozen=True,slots=True)
class SinkPeer:
    request: decrypt.DecryptRequest
    scope_sha256: str
    peer_receipt_sha256: str


@dataclass(frozen=True,slots=True,repr=False)
class DecryptCommit:
    claim: bytes
    pending: bytes
    committed: bytes


def verified_name(slot):
    if type(slot) is not int or not 1<=slot<=5:
        raise _deny()
    return f'fresh-native-sink-{slot}.verified'


def _expected_delivery(req):
    return decrypt.DecryptDelivery(req.challenge_sha256,req.sink_ref,req.slot)


def verify_commit(req,commit):
    """Accept only complete external v2 receipt bound to both exact predecessors."""
    if type(commit) is not DecryptCommit:
        raise _deny()
    expected=_expected_delivery(req)
    claim=public.canonical({'schema':'kaori.external_decrypt.claim.v1','project':req.project,'source':req.source,
        'session_nonce':req.session_nonce,'slot':req.slot,'quorum':req.quorum,'challenge_sha256':req.challenge_sha256,
        'ciphertext_sha256':req.ciphertext_sha256,'encryption_fingerprint':req.encryption_fingerprint,
        'primary_fingerprint':req.primary_fingerprint,'sink_ref':req.sink_ref,
        'issued_at':req.issued.isoformat(),'expires_at':req.expires.isoformat(),
        'key_identity':asdict(req.key_identity),'claim_identity':asdict(req.claim_identity),**public.FLAGS})
    pending=public.canonical({'schema':'kaori.external_decrypt.delivery_pending.v1',
        'claim_sha256':sha256(claim).hexdigest(),'delivery':asdict(expected),**public.FLAGS})
    committed=public.canonical({'schema':'kaori.external_decrypt.delivered.v2','claim_sha256':sha256(claim).hexdigest(),
        'pending_sha256':sha256(pending).hexdigest(),'delivery':asdict(expected),**public.FLAGS})
    if (commit.claim,commit.pending,commit.committed)!=(claim,pending,committed):
        raise _deny()
    return sha256(committed).hexdigest()


class ProtectedUnsealSink:
    def __init__(self,state,scope,*,clock,qualify_peer,qualify_commit):
        if (
            type(scope) is not quorum.UnsealScope or state!=admission.PARENT/scope.binding.project
            or state.resolve(strict=True)!=state or not all(callable(x) for x in (clock,qualify_peer,qualify_commit))
        ):
            raise _deny()
        self.state,self.scope=state,scope
        self.scope_sha256=sha256(public.canonical(asdict(scope))).hexdigest()
        self.clock,self.qualify_peer,self.qualify_commit=clock,qualify_peer,qualify_commit
        self._lock=threading.RLock()
        self._peer=self._material=self._marker=self._accepted=self._commit=None
        self._failed=False
        self._completed={}

    def _wipe(self):
        if type(self._material) is bytearray:
            self._material[:]=b'\0'*len(self._material)
        self._material=None

    def abort(self):
        with self._lock:
            self._failed=True
            self._wipe()

    def _fresh(self,req):
        now=self.clock()
        if (
            type(now) is not datetime or now.utcoffset()!=timedelta(0)
            or type(req.issued) is not datetime or req.issued.utcoffset()!=timedelta(0)
            or req.expires!=req.issued+decrypt.WINDOW or not req.issued<=now<req.expires
        ):
            raise _deny()

    def _current(self,peer):
        if (
            self._failed or type(peer) is not SinkPeer or type(peer.request) is not decrypt.DecryptRequest
            or peer.scope_sha256!=self.scope_sha256
            or not re.fullmatch(r'[a-f0-9]{64}',peer.peer_receipt_sha256)
        ):
            raise _deny()
        req=peer.request
        if (
            (req.project,req.source,req.quorum,req.session_nonce)!=(self.scope.binding.project,self.scope.binding.source,self.scope.quorum,self.scope.readiness.session_nonce)
            or type(req.slot) is not int or req.slot not in self.scope.quorum
            or any(not re.fullmatch(r'[a-f0-9]{64}',value) for value in (req.challenge_sha256,req.ciphertext_sha256,req.sink_ref))
            or self.qualify_peer(req)!=peer
        ):
            raise _deny()
        self._fresh(req)
        return req

    def _records(self,fd,req,*,active=True):
        if (
            sha256(delivery._read(fd,admission.DISPATCH)).hexdigest()!=self.scope.dispatch_sha256
            or sha256(delivery._read(fd,custody.COMPLETE)).hexdigest()!=self.scope.custody_complete_sha256
        ):
            raise _deny()
        dispatch=delivery._read(fd,admission.DISPATCH)
        pending=delivery._read(fd,custody.PENDING)
        complete=delivery._read(fd,custody.COMPLETE)
        data=json.loads(complete)
        pending_data=json.loads(pending)
        dispatch_data=json.loads(dispatch)
        if (
            public.canonical(dispatch_data)!=dispatch
            or dispatch_data.get('escrow_readiness_sha256')!=sha256(public.canonical(asdict(self.scope.readiness))).hexdigest()
            or public.canonical(data)!=complete or public.canonical(pending_data)!=pending
            or data.get('schema')!='kaori.native_encrypted_custody.complete.v1'
            or pending_data.get('schema')!='kaori.native_encrypted_custody.pending.v1'
            or data.get('pending_sha256')!=sha256(pending).hexdigest()
            or data.get('dispatch_sha256')!=self.scope.dispatch_sha256
            or pending_data.get('dispatch_sha256')!=self.scope.dispatch_sha256
            or data.get('ciphertext_sha256')!=pending_data.get('ciphertext_sha256')
            or data['ciphertext_sha256'][req.slot-1]!=req.ciphertext_sha256
            or any(data.get(key) is not value or pending_data.get(key) is not value for key,value in public.FLAGS.items())
        ):
            raise _deny()
        names=set(os.listdir(fd))
        if {name for name in names if name.startswith('fresh-native-sink-') and name.endswith('.verified')}!=set(self._completed):
            raise _deny()
        if any(delivery._read(fd,name)!=raw for name,raw in self._completed.items()):
            raise _deny()
        if active:
            if delivery._read(fd,PENDING)!=self._marker:
                raise _deny()
            if self._accepted is None:
                if ACCEPTED in names:
                    raise _deny()
            elif delivery._read(fd,ACCEPTED)!=self._accepted:
                raise _deny()
        elif PENDING in names or ACCEPTED in names:
            raise _deny()

    def stage(self,peer,material):
        with self._lock:
            try:
                req=self._current(peer)
                if (
                    self._peer is not None or type(material) is not bytearray or not 0<len(material)<=decrypt.MAX_MATERIAL
                    or len(self._completed)>=3 or req.slot!=self.scope.quorum[len(self._completed)]
                ):
                    raise _deny()
                with delivery._locked(self.state) as fd:
                    self._records(fd,req,active=False)
                    self._marker=public.canonical({'schema':'kaori.native_sink.pending.v1','scope_sha256':self.scope_sha256,
                        'delivery':asdict(_expected_delivery(req)),'ciphertext_sha256':req.ciphertext_sha256,
                        'peer_receipt_sha256':peer.peer_receipt_sha256,**public.FLAGS})
                    delivery._create(fd,PENDING,self._marker)
                    self._current(peer)
                    self._records(fd,req)
                    self._fresh(req)
                    self._peer=peer
                    self._material=bytearray(material)
                return _expected_delivery(req)
            except Exception:
                self._failed=True
                self._wipe()
                raise _deny() from None

    def qualify_delivery(self,req):
        """Read back the public pending acceptance; not native unseal completion."""
        with self._lock:
            if self._peer is None or self._material is None or self._current(self._peer)!=req:
                raise _deny()
            with delivery._locked(self.state) as fd:
                self._records(fd,req)
                self._fresh(req)
            return _expected_delivery(req)

    def current_admission(self,slot):
        # Native quorum holds the same state lock during apply. Read exact
        # records without recursive flock; genuine ingress is qualified again.
        with self._lock:
            if self._peer is None or self._accepted is None or self._commit is None:
                raise _deny()
            req=self._current(self._peer)
            if slot!=req.slot or self.qualify_commit(req)!=self._commit:
                raise _deny()
            verify_commit(req,self._commit)
            fd=os.open(self.state,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                delivery._same_directory(self.state,fd)
                self._records(fd,req)
            finally:
                os.close(fd)
            self._fresh(req)
            return quorum.ShareAdmission(self.scope_sha256,_expected_delivery(req),req.issued,req.expires)

    def consume(self,controller):
        with self._lock:
            try:
                if (type(controller) is not quorum.NativeUnsealQuorum or controller.scope!=self.scope
                        or controller.state!=self.state or controller.qualify_share!=self.current_admission
                        or self._peer is None or self._material is None):
                    raise _deny()
                req=self._current(self._peer)
                commit=self.qualify_commit(req)
                digest=verify_commit(req,commit)
                with delivery._locked(self.state) as fd:
                    self._records(fd,req)
                    self._current(self._peer)
                    if self.qualify_commit(req)!=commit:
                        raise _deny()
                    self._fresh(req)
                    accepted=public.canonical({'schema':'kaori.native_sink.accepted.v1','pending_sha256':sha256(self._marker).hexdigest(),
                        'external_committed_sha256':digest,**public.FLAGS})
                    delivery._create(fd,ACCEPTED,accepted)
                    self._commit,self._accepted=commit,accepted
                    self._records(fd,req)
                offer=self.current_admission(req.slot)
                result=controller.apply(offer,self._material)
                self._wipe()
                self.current_admission(req.slot)
                with delivery._locked(self.state) as fd:
                    self._records(fd,req)
                    self._current(self._peer)
                    if self.qualify_commit(req)!=commit:
                        raise _deny()
                    self._records(fd,req)
                    self._fresh(req)
                    name=verified_name(req.slot)
                    complete=public.canonical({'schema':'kaori.native_sink.verified.v1',
                        'accepted_sha256':sha256(accepted).hexdigest(),'native_observation':asdict(result),**public.FLAGS})
                    delivery._create(fd,name,complete)
                    self._completed[name]=complete
                    self._records(fd,req)
                    self._fresh(req)
                    os.unlink(ACCEPTED,dir_fd=fd)
                    os.unlink(PENDING,dir_fd=fd)
                    os.fsync(fd)
                self._peer=self._marker=self._accepted=self._commit=None
                return result
            except Exception:
                self._failed=True
                self._wipe()
                raise _deny() from None


    def cluster(self,controller):
        """Return a cluster only after all three independent sink commits are present."""
        with self._lock:
            try:
                if (
                    self._failed or self._peer is not None or self._material is not None
                    or type(controller) is not quorum.NativeUnsealQuorum or controller.scope!=self.scope
                    or controller.state!=self.state or controller.qualify_share!=self.current_admission
                    or set(self._completed)!={verified_name(slot) for slot in self.scope.quorum}
                ):
                    raise _deny()
                def check():
                    with delivery._locked(self.state) as fd:
                        names=set(os.listdir(fd))
                        if {PENDING,ACCEPTED}.intersection(names) or any(
                            delivery._read(fd,name)!=raw for name,raw in self._completed.items()
                        ):
                            raise _deny()
                check()
                value=controller.cluster()
                check()
                return value
            except Exception:
                self._failed=True
                raise _deny() from None
