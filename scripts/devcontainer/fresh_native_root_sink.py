"""Post-unseal owner/root sink. A staged token never authorizes root execution.

The independently qualified selected installer must bind the signed owner,
actual unsealed provider, external committed root decrypt and exact native
quorum/sink records. The root buffer is one-shot memory only. The protected
native consumer must independently prove recovery and root retirement.
No stock launcher or provider operation is invoked by this module alone.
"""
from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import UUID

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_external_decrypt as decrypt
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_protected_sink as shares
from scripts.devcontainer import fresh_native_provider_executor as executor
from scripts.devcontainer import fresh_native_unseal_quorum as quorum
from scripts.devcontainer.fresh_installer_consumer import ClusterObservation

PENDING='fresh-native-root.pending.json'
ACCEPTED='fresh-native-root.accepted.json'
COMPLETE='fresh-native-root.complete.json'
REFUSED='fresh-native-root.refused.json'
LAUNCH='fresh-native-root.launch.json'


def _deny():
    return ValueError('Protected native root handoff not qualified; preserve target and custody without retry')


@dataclass(frozen=True,slots=True)
class RootScope:
    unseal: quorum.UnsealScope
    cluster_id: str
    init_completion_sha256: str
    quorum_complete_sha256: str
    sink_receipt_sha256: tuple[str,...]
    owner: identity.Principal
    root_fingerprint: str
    root_ciphertext_sha256: str


@dataclass(frozen=True,slots=True)
class RootPeer:
    request: decrypt.DecryptRequest
    scope_sha256: str
    owner: identity.Principal
    peer_receipt_sha256: str


@dataclass(frozen=True,slots=True)
class RootCompletion:
    cluster_id: str
    startup_receipt_sha256: str
    administrator_receipt_sha256: str
    recovery_enrollment_sha256: str
    pre_retirement_proof_sha256: str
    root_retirement_sha256: str
    post_retirement_proof_sha256: str


def _digest(value):
    return sha256(value).hexdigest()


def _valid(scope):
    if (
        type(scope) is not RootScope or type(scope.unseal) is not quorum.UnsealScope
        or type(scope.unseal.readiness) is not admission.EscrowReadiness
        or scope.unseal.readiness.roster_sha256!=scope.unseal.roster_sha256
        or str(UUID(scope.cluster_id))!=scope.cluster_id
        or type(scope.sink_receipt_sha256) is not tuple or len(scope.sink_receipt_sha256)!=3
        or len(set(scope.sink_receipt_sha256))!=3
        or type(scope.owner) is not identity.Principal or (scope.owner.role,scope.owner.slot)!=('owner',0)
        or not re.fullmatch(r'[A-F0-9]{40}',scope.root_fingerprint)
        or any(not re.fullmatch(r'[a-f0-9]{64}',x) for x in (scope.init_completion_sha256,scope.quorum_complete_sha256,
            *scope.sink_receipt_sha256,scope.root_ciphertext_sha256,scope.owner.subject_ref,scope.owner.key_pin,scope.owner.enrollment_sha256))
    ):
        raise _deny()


def verify_bootstrap_records(fd,scope):
    """Exact encrypted custody, init, all three native/sink receipts and cluster."""
    _valid(scope)
    unseal=scope.unseal
    digest=_digest(public.canonical(asdict(unseal)))
    names=set(os.listdir(fd))
    if {executor.PENDING,quorum.PENDING,shares.PENDING,shares.ACCEPTED}.intersection(names):
        raise _deny()
    dispatch=delivery._read(fd,admission.DISPATCH)
    custody_pending=delivery._read(fd,custody.PENDING)
    custody_complete=delivery._read(fd,custody.COMPLETE)
    data=json.loads(custody_complete)
    pending=json.loads(custody_pending)
    init=delivery._read(fd,executor.COMPLETE)
    init_data=json.loads(init)
    complete=delivery._read(fd,quorum.COMPLETE)
    complete_data=json.loads(complete)
    if (
        _digest(dispatch)!=unseal.dispatch_sha256
        or json.loads(dispatch).get('escrow_readiness_sha256')!=_digest(public.canonical(asdict(unseal.readiness)))
        or _digest(custody_complete)!=unseal.custody_complete_sha256
        or public.canonical(data)!=custody_complete or public.canonical(pending)!=custody_pending
        or data.get('schema')!='kaori.native_encrypted_custody.complete.v1'
        or pending.get('schema')!='kaori.native_encrypted_custody.pending.v1'
        or data.get('pending_sha256')!=_digest(custody_pending)
        or data.get('dispatch_sha256')!=unseal.dispatch_sha256 or pending.get('dispatch_sha256')!=unseal.dispatch_sha256
        or data.get('ciphertext_sha256')!=pending.get('ciphertext_sha256')
        or data['ciphertext_sha256'][5]!=scope.root_ciphertext_sha256
        or pending['recipient_fingerprints'][5]!=scope.root_fingerprint
        or _digest(init)!=scope.init_completion_sha256 or public.canonical(init_data)!=init
        or init_data.get('schema')!='kaori.native_init_executor.complete.v1'
        or init_data.get('custody_complete_sha256')!=unseal.custody_complete_sha256
        or _digest(complete)!=scope.quorum_complete_sha256 or public.canonical(complete_data)!=complete
        or complete_data.get('schema')!='kaori.native_unseal.complete.v1'
        or complete_data.get('scope_sha256')!=digest or complete_data.get('cluster_id')!=scope.cluster_id
        or any(row.get(key) is not value for row in (data,pending,init_data,complete_data) for key,value in public.FLAGS.items())
    ):
        raise _deny()
    steps=[]
    nonce=None
    for index,slot in enumerate(unseal.quorum):
        native=delivery._read(fd,f'fresh-native-unseal-{slot}.verified')
        receipt=delivery._read(fd,shares.verified_name(slot))
        native_data,receipt_data=json.loads(native),json.loads(receipt)
        if (
            _digest(receipt)!=scope.sink_receipt_sha256[index]
            or public.canonical(native_data)!=native or public.canonical(receipt_data)!=receipt
            or native_data.get('schema')!='kaori.native_unseal.step.v1'
            or receipt_data.get('schema')!='kaori.native_sink.verified.v1'
            or receipt_data.get('native_observation')!=native_data.get('after')
            or any(row.get(key) is not value for row in (native_data,receipt_data) for key,value in public.FLAGS.items())
        ):
            raise _deny()
        observed=native_data['after']
        if observed.get('binding')!=asdict(unseal.binding):
            raise _deny()
        if index<2:
            if (observed.get('sealed') is not True or observed.get('progress')!=index+1
                    or observed.get('cluster_id') is not None or str(UUID(observed['nonce']))!=observed['nonce']
                    or (nonce is not None and observed['nonce']!=nonce)):
                raise _deny()
            nonce=observed['nonce']
        elif (observed.get('sealed') is not False or observed.get('progress')!=0
                or observed.get('nonce')!='' or observed.get('cluster_id')!=scope.cluster_id):
            raise _deny()
        steps.append(_digest(native))
    if complete_data.get('steps')!=steps:
        raise _deny()
    return ClusterObservation(unseal.binding,scope.cluster_id,True,False)


def launcher_wire(scope):
    _valid(scope)
    return public.canonical({'schema':'kaori.native_root.launch.v1',
        'scope_sha256':_digest(public.canonical(asdict(scope))),
        'cluster_id':scope.cluster_id,**public.FLAGS})


def refusal_wire(scope):
    _valid(scope)
    return public.canonical({'schema':'kaori.native_root.refused.v1',
        'scope_sha256':_digest(public.canonical(asdict(scope))),
        'cluster_id':scope.cluster_id,'reason':'selected-host-continuation-failed',
        'launcher_sha256':_digest(launcher_wire(scope)),
        'native_cessation_verified':False,**public.FLAGS})


def refuse_continuation(state,scope):
    """One-shot host fault latch. Does not claim any in-flight command stopped."""
    if state!=admission.PARENT/scope.unseal.binding.project or state.resolve(strict=True)!=state:
        raise _deny()
    raw=refusal_wire(scope)
    with delivery._locked(state) as fd:
        # Denial-only: do not require positive bootstrap currentness.
        if delivery._read(fd,LAUNCH)!=launcher_wire(scope):
            raise _deny()
        if REFUSED not in os.listdir(fd):
            delivery._create(fd,REFUSED,raw)
        if delivery._read(fd,REFUSED)!=raw:
            raise _deny()
    return read_refusal(state,scope)


def read_refusal(state,scope):
    if state!=admission.PARENT/scope.unseal.binding.project or state.resolve(strict=True)!=state:
        raise _deny()
    with delivery._locked(state) as fd:
        raw=delivery._read(fd,REFUSED)
        if raw!=refusal_wire(scope) or delivery._read(fd,LAUNCH)!=launcher_wire(scope):
            raise _deny()
    return _digest(raw)


class ProtectedRootSink:
    def __init__(self,state,scope,*,clock,qualify_scope,qualify_owner,qualify_commit,observe_cluster,qualify_roster,qualify_accepted_commit):
        _valid(scope)
        if state!=admission.PARENT/scope.unseal.binding.project or state.resolve(strict=True)!=state:
            raise _deny()
        self.state,self.scope=state,scope
        self.scope_sha256=_digest(public.canonical(asdict(scope)))
        self.clock,self.qualify_scope,self.qualify_owner,self.qualify_commit,self.observe_cluster=clock,qualify_scope,qualify_owner,qualify_commit,observe_cluster
        self._lock=threading.RLock()
        self._peer=self._material=self._pending=self._accepted=None
        self._failed=False
        if not callable(qualify_roster) or not callable(qualify_accepted_commit):
            raise _deny()
        self.qualify_roster,self.qualify_accepted_commit=qualify_roster,qualify_accepted_commit
        self._executing=False
        self._roster()

    def _roster(self):
        roster=self.qualify_roster()
        scope=self.scope
        unseal=scope.unseal
        if (
            type(roster) is not identity.QualifiedRoster
            or (roster.project,roster.source,roster.session_nonce,roster.quorum,roster.fingerprint)!=(
                unseal.binding.project,unseal.binding.source,unseal.readiness.session_nonce,unseal.quorum,unseal.roster_sha256)
            or roster.principals[0]!=scope.owner
            or roster.qualify_principal(scope.owner)!=scope.owner
        ):
            raise _deny()
        now=self.clock()
        if (
            type(now) is not datetime or now.utcoffset()!=timedelta(0)
            or not roster.issued<=now<roster.issued+identity.ROSTER_WINDOW
        ):
            raise _deny()
        return roster

    def _wipe(self):
        if type(self._material) is bytearray:
            self._material[:]=b'\0'*len(self._material)
        self._material=None

    def abort(self):
        with self._lock:
            self._failed=True
            self._wipe()

    def _cluster(self,fd):
        self._roster()
        if REFUSED in os.listdir(fd):
            raise _deny()
        expected=verify_bootstrap_records(fd,self.scope)
        if self.qualify_scope()!=self.scope or self.observe_cluster()!=expected:
            raise _deny()
        if REFUSED in os.listdir(fd) or verify_bootstrap_records(fd,self.scope)!=expected:
            raise _deny()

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
            self._failed or type(peer) is not RootPeer or type(peer.request) is not decrypt.DecryptRequest
            or peer.scope_sha256!=self.scope_sha256 or peer.owner!=self.scope.owner
            or not re.fullmatch(r'[a-f0-9]{64}',peer.peer_receipt_sha256)
        ):
            raise _deny()
        self._roster()
        req=peer.request
        unseal=self.scope.unseal
        if (
            (req.project,req.source,req.session_nonce,req.quorum,req.slot)!=(
                unseal.binding.project,unseal.binding.source,unseal.readiness.session_nonce,unseal.quorum,6)
            or req.ciphertext_sha256!=self.scope.root_ciphertext_sha256 or req.encryption_fingerprint!=self.scope.root_fingerprint
            or any(not re.fullmatch(r'[a-f0-9]{64}',x) for x in (req.challenge_sha256,req.sink_ref))
            or self.qualify_owner(req)!=peer
        ):
            raise _deny()
        self._fresh(req)
        return req

    def stage(self,peer,material):
        with self._lock:
            try:
                req=self._current(peer)
                if self._peer is not None or type(material) is not bytearray or re.fullmatch(rb'[!-~]{1,1024}',material) is None:
                    raise _deny()
                with delivery._locked(self.state) as fd:
                    self._cluster(fd)
                    if {PENDING,ACCEPTED,COMPLETE}.intersection(os.listdir(fd)):
                        raise _deny()
                    result=decrypt.DecryptDelivery(req.challenge_sha256,req.sink_ref,6)
                    self._pending=public.canonical({'schema':'kaori.native_root.pending.v1','scope_sha256':self.scope_sha256,
                        'delivery':asdict(result),'owner_enrollment_sha256':peer.owner.enrollment_sha256,
                        'peer_receipt_sha256':peer.peer_receipt_sha256,**public.FLAGS})
                    delivery._create(fd,PENDING,self._pending)
                    self._current(peer)
                    self._cluster(fd)
                    if delivery._read(fd,PENDING)!=self._pending:
                        raise _deny()
                    self._fresh(req)
                    self._peer=peer
                    self._material=bytearray(material)
                return result
            except BaseException as exc:
                self.abort()
                if not isinstance(exc,Exception):
                    raise
                raise _deny() from None

    def qualify_delivery(self,req):
        with self._lock:
            if self._peer is None or self._material is None or self._current(self._peer)!=req:
                raise _deny()
            with delivery._locked(self.state) as fd:
                self._cluster(fd)
                if delivery._read(fd,PENDING)!=self._pending:
                    raise _deny()
                self._fresh(req)
            return decrypt.DecryptDelivery(req.challenge_sha256,req.sink_ref,6)

    def prefix(self):
        """Public continuation anchor; initial five plaintext slots were never delivered."""
        from scripts.devcontainer.fresh_credential_announcement import EncryptedPrefix

        with self._lock:
            if self._failed or self._peer is None or self._accepted is None or self._pending is None:
                raise _deny()
            commit=self.qualify_accepted_commit(self._peer.request)
            digest=shares.verify_commit(self._peer.request,commit)
            expected=public.canonical({'schema':'kaori.native_root.accepted.v1',
                'pending_sha256':_digest(self._pending),'external_committed_sha256':digest,**public.FLAGS})
            with delivery._locked(self.state) as fd:
                self._cluster(fd)
                if self.qualify_accepted_commit(self._peer.request)!=commit or self._accepted!=expected or delivery._read(fd,PENDING)!=self._pending or delivery._read(fd,ACCEPTED)!=expected:
                    raise _deny()
            unseal=self.scope.unseal
            return EncryptedPrefix(unseal.binding.project,unseal.binding.source,unseal.readiness.session_nonce,
                self.scope.cluster_id,self.scope_sha256,unseal.custody_complete_sha256,self.scope.quorum_complete_sha256,
                _digest(self._pending),_digest(self._accepted))

    def accept(self):
        """Finish the short-lived decrypt transport without starting any phase."""
        with self._lock:
            try:
                if self._peer is None or self._material is None or self._accepted is not None:
                    raise _deny()
                req=self._current(self._peer)
                commit=self.qualify_commit(req)
                digest=shares.verify_commit(req,commit)
                with delivery._locked(self.state) as fd:
                    self._cluster(fd)
                    if delivery._read(fd,PENDING)!=self._pending or self.qualify_commit(req)!=commit or self.qualify_accepted_commit(req)!=commit:
                        raise _deny()
                    accepted=public.canonical({'schema':'kaori.native_root.accepted.v1','pending_sha256':_digest(self._pending),
                        'external_committed_sha256':digest,**public.FLAGS})
                    delivery._create(fd,ACCEPTED,accepted)
                    self._accepted=accepted
                    self._cluster(fd)
                    self._current(self._peer)
                    if self.qualify_commit(req)!=commit or self.qualify_accepted_commit(req)!=commit or delivery._read(fd,PENDING)!=self._pending or delivery._read(fd,ACCEPTED)!=accepted:
                        raise _deny()
                    self._fresh(req)
                return _digest(accepted)
            except BaseException as exc:
                self.abort()
                if not isinstance(exc,Exception):
                    raise
                raise _deny() from None

    def consume_accepted(self,*,perform,qualify_completion):
        """One-shot native continuation; no transport TTL extension or retry."""
        try:
            with self._lock:
                if self._failed or self._executing or self._material is None:
                    raise _deny()
                prefix=self.prefix()
                self._executing=True
                material=self._material
            result=perform(self.scope,material)
            with self._lock:
                self._wipe()
                if (
                    self._failed or self.prefix()!=prefix
                    or type(result) is not RootCompletion or result.cluster_id!=self.scope.cluster_id
                    or len(set(asdict(result).values()))!=7
                    or any(not re.fullmatch(r'[a-f0-9]{64}',value) for key,value in asdict(result).items() if key!='cluster_id')
                    or qualify_completion(self.scope)!=result
                ):
                    raise _deny()
                with delivery._locked(self.state) as fd:
                    self._cluster(fd)
                    if qualify_completion(self.scope)!=result or delivery._read(fd,PENDING)!=self._pending or delivery._read(fd,ACCEPTED)!=self._accepted:
                        raise _deny()
                    record=public.canonical({'schema':'kaori.native_root.complete.v1',
                        'accepted_sha256':_digest(self._accepted),'scope_sha256':self.scope_sha256,
                        'retirement':asdict(result),**public.FLAGS})
                    delivery._create(fd,COMPLETE,record)
                    if delivery._read(fd,COMPLETE)!=record:
                        raise _deny()
                    os.unlink(PENDING,dir_fd=fd)
                    os.fsync(fd)
                return result
        except BaseException as exc:
            self.abort()
            if not isinstance(exc,Exception):
                raise
            raise _deny() from None
        finally:
            with self._lock:
                self._wipe()

    def consume(self,*,perform,qualify_completion):
        self.accept()
        return self.consume_accepted(perform=perform,qualify_completion=qualify_completion)
