"""Sequential native unseal admission/cohort state, no live provider invocation.

The actual controller must independently bind the decrypted recipient delivery,
protected native sink, signed roster, target and provider command ownership. Never
collect a plaintext quorum in one bundle; accept one bounded ephemeral share at
a time, and read independent exact provider state after each one-use attempt.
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

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_external_decrypt as decrypt
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_preinit_decision as preinit
from scripts.devcontainer.fresh_installer_consumer import ClusterObservation

SESSION='fresh-native-unseal.session.json'
PENDING='fresh-native-unseal.pending.json'
COMPLETE='fresh-native-unseal.complete.json'


def _deny():
    return ValueError('Native unseal quorum unqualified; preserve provider and independent custody without retry')


@dataclass(frozen=True,slots=True)
class UnsealScope:
    binding: preinit.PreInitBinding
    dispatch_sha256: str
    custody_complete_sha256: str
    roster_sha256: str
    quorum: tuple[int,...]
    readiness: admission.EscrowReadiness


@dataclass(frozen=True,slots=True)
class ShareAdmission:
    scope_sha256: str
    delivery: decrypt.DecryptDelivery
    issued: datetime
    expires: datetime


@dataclass(frozen=True,slots=True)
class SealObservation:
    binding: preinit.PreInitBinding
    sealed: bool
    progress: int
    nonce: str
    cluster_id: str|None


def _valid_observation(value,binding):
    if (
        type(value) is not SealObservation or value.binding!=binding or type(value.sealed) is not bool
        or type(value.progress) is not int or type(value.nonce) is not str
    ):
        raise _deny()
    if value.sealed:
        if value.progress not in (0,1,2) or value.cluster_id is not None:
            raise _deny()
        if value.progress==0:
            if value.nonce!='':
                raise _deny()
        elif str(UUID(value.nonce))!=value.nonce:
            raise _deny()
    elif value.progress!=0 or value.nonce!='' or str(UUID(value.cluster_id))!=value.cluster_id:
        raise _deny()
    return value


def seal_observation(binding,status,rc):
    """Canonical 3-of-5 Shamir/PG seal status; no credential reads or command."""
    try:
        if (
            not preinit._valid(binding) or type(status) is not dict
            or type(rc) is not int or type(status.get('sealed')) is not bool
            or rc!=(2 if status['sealed'] else 0)
            or status.get('initialized') is not True or status.get('type')!='shamir'
            or type(status.get('t')) is not int or status['t']!=3
            or type(status.get('n')) is not int or status['n']!=5
            or status.get('storage_type')!='postgresql'
            or status.get('migration') is not False or status.get('recovery_seal') is not False
        ):
            raise _deny()
        return _valid_observation(SealObservation(binding,status['sealed'],status['progress'],status['nonce'],
            status.get('cluster_id') or None),binding)
    except Exception:
        raise _deny() from None


class NativeUnsealQuorum:
    def __init__(self,state,scope,*,qualify_scope,qualify_share,observe,submit,clock):
        try:
            if (
                type(scope) is not UnsealScope or not preinit._valid(scope.binding)
                or state!=admission.PARENT/scope.binding.project or state.resolve(strict=True)!=state
                or any(not re.fullmatch(r'[a-f0-9]{64}',x) for x in (scope.dispatch_sha256,scope.custody_complete_sha256,scope.roster_sha256))
                or type(scope.readiness) is not admission.EscrowReadiness
                or (scope.readiness.binding,scope.readiness.roster_sha256)!=(scope.binding,scope.roster_sha256)
                or not re.fullmatch(r'[a-f0-9]{32}',scope.readiness.session_nonce)
                or type(scope.quorum) is not tuple or len(scope.quorum)!=3 or len(set(scope.quorum))!=3
                or any(type(slot) is not int or not 1<=slot<=5 for slot in scope.quorum)
                or not all(callable(value) for value in (qualify_scope,qualify_share,observe,submit,clock))
            ):
                raise _deny()
            self.state,self.scope=state,scope
            self.qualify_scope,self.qualify_share,self.observe,self.submit,self.clock=qualify_scope,qualify_share,observe,submit,clock
            self.scope_sha256=sha256(public.canonical(asdict(scope))).hexdigest()
            self._lock=threading.RLock()
            self._failed=False
            self._completed={}
            self._challenges=set()
            self._sinks=set()
            self._status=SealObservation(scope.binding,True,0,'',None)
            self._session=public.canonical({'schema':'kaori.native_unseal.session.v1',
                'scope_sha256':self.scope_sha256,'quorum':scope.quorum,**public.FLAGS})
            with delivery._locked(state) as fd:
                if any(name.startswith('fresh-native-unseal.') or name.startswith('fresh-native-unseal-') for name in os.listdir(fd)):
                    raise _deny()
                self._custody(fd)
                self._current(self._status)
                delivery._create(fd,SESSION,self._session)
                self._records(fd)
        except Exception:
            raise _deny() from None

    def _custody(self,fd):
        dispatch=delivery._read(fd,admission.DISPATCH)
        pending=delivery._read(fd,custody.PENDING)
        complete=delivery._read(fd,custody.COMPLETE)
        data=json.loads(complete)
        pending_data=json.loads(pending)
        dispatch_data=json.loads(dispatch)
        if (
            sha256(dispatch).hexdigest()!=self.scope.dispatch_sha256
            or public.canonical(dispatch_data)!=dispatch
            or dispatch_data.get('escrow_readiness_sha256')!=sha256(public.canonical(asdict(self.scope.readiness))).hexdigest()
            or sha256(complete).hexdigest()!=self.scope.custody_complete_sha256
            or public.canonical(data)!=complete or public.canonical(pending_data)!=pending
            or data.get('schema')!='kaori.native_encrypted_custody.complete.v1'
            or pending_data.get('schema')!='kaori.native_encrypted_custody.pending.v1'
            or data.get('pending_sha256')!=sha256(pending).hexdigest()
            or data.get('dispatch_sha256')!=self.scope.dispatch_sha256
            or pending_data.get('dispatch_sha256')!=self.scope.dispatch_sha256
            or data.get('ciphertext_sha256')!=pending_data.get('ciphertext_sha256')
            or any(data.get(key) is not value or pending_data.get(key) is not value for key,value in public.FLAGS.items())
        ):
            raise _deny()

    def _records(self,fd,pending=None,complete=None):
        self._custody(fd)
        if delivery._read(fd,SESSION)!=self._session:
            raise _deny()
        names=set(os.listdir(fd))
        if (pending is None and PENDING in names) or (pending is not None and delivery._read(fd,PENDING)!=pending):
            raise _deny()
        if (complete is None and COMPLETE in names) or (complete is not None and delivery._read(fd,COMPLETE)!=complete):
            raise _deny()
        if {name for name in names if name.startswith('fresh-native-unseal-') and name.endswith('.verified')}!=set(self._completed):
            raise _deny()
        if any(delivery._read(fd,name)!=raw for name,raw in self._completed.items()):
            raise _deny()

    def _current(self,expected):
        if self._failed or self.qualify_scope()!=self.scope or _valid_observation(self.observe(),self.scope.binding)!=expected:
            raise _deny()
        if self.qualify_scope()!=self.scope:
            raise _deny()

    def _fresh(self,offered):
        now=self.clock()
        if (
            type(now) is not datetime or now.utcoffset()!=timedelta(0)
            or type(offered.issued) is not datetime or offered.issued.utcoffset()!=timedelta(0)
            or offered.expires!=offered.issued+decrypt.WINDOW or not offered.issued<=now<offered.expires
        ):
            raise _deny()

    def apply(self,offered,material):
        with self._lock:
            try:
                index=len(self._completed)
                if (
                    self._failed or index>=3 or type(offered) is not ShareAdmission
                    or offered.scope_sha256!=self.scope_sha256 or type(offered.delivery) is not decrypt.DecryptDelivery
                    or offered.delivery.slot!=self.scope.quorum[index]
                    or any(not re.fullmatch(r'[a-f0-9]{64}',value) for value in (offered.delivery.challenge_sha256,offered.delivery.sink_ref))
                    or offered.delivery.challenge_sha256 in self._challenges or offered.delivery.sink_ref in self._sinks
                    or type(material) is not bytearray or not 0<len(material)<=decrypt.MAX_MATERIAL
                    or self.qualify_share(offered.delivery.slot)!=offered
                ):
                    raise _deny()
                self._fresh(offered)
                slot=offered.delivery.slot
                with delivery._locked(self.state) as fd:
                    self._records(fd)
                    self._current(self._status)
                    attempt=public.canonical({'schema':'kaori.native_unseal.attempt.v1','scope_sha256':self.scope_sha256,
                        'slot':slot,'delivery':asdict(offered.delivery),'issued_at':offered.issued.isoformat(),
                        'expires_at':offered.expires.isoformat(),'before':asdict(self._status),**public.FLAGS})
                    delivery._create(fd,PENDING,attempt)
                    self._records(fd,pending=attempt)
                    self._current(self._status)
                    if self.qualify_share(slot)!=offered:
                        raise _deny()
                    self._records(fd,pending=attempt)
                    self._fresh(offered)
                    result=_valid_observation(self.submit(slot,material),self.scope.binding)
                    material[:]=b'\0'*len(material)
                    if index<2:
                        if not result.sealed or result.progress!=index+1 or (index and result.nonce!=self._status.nonce):
                            raise _deny()
                    elif result.sealed:
                        raise _deny()
                    self._current(result)
                    if self.qualify_share(slot)!=offered:
                        raise _deny()
                    self._records(fd,pending=attempt)
                    self._current(result)
                    if self.qualify_share(slot)!=offered:
                        raise _deny()
                    self._fresh(offered)
                    name=f'fresh-native-unseal-{slot}.verified'
                    verified=public.canonical({'schema':'kaori.native_unseal.step.v1',
                        'attempt_sha256':sha256(attempt).hexdigest(),'after':asdict(result),**public.FLAGS})
                    delivery._create(fd,name,verified)
                    self._completed[name]=verified
                    self._records(fd,pending=attempt)
                    self._current(result)
                    if self.qualify_share(slot)!=offered:
                        raise _deny()
                    self._fresh(offered)
                    self._records(fd,pending=attempt)
                    complete=None
                    if index==2:
                        complete=public.canonical({'schema':'kaori.native_unseal.complete.v1',
                            'scope_sha256':self.scope_sha256,'cluster_id':result.cluster_id,
                            'steps':[sha256(x).hexdigest() for x in self._completed.values()],**public.FLAGS})
                        # Keep the active attempt until every final admission
                        # check succeeds, including independent provider readback.
                        self._current(result)
                        if self.qualify_share(slot)!=offered:
                            raise _deny()
                        self._records(fd,pending=attempt)
                        self._fresh(offered)
                        delivery._create(fd,COMPLETE,complete)
                        self._records(fd,pending=attempt,complete=complete)
                    self._fresh(offered)
                    os.unlink(PENDING,dir_fd=fd)
                    os.fsync(fd)
                    self._records(fd,complete=complete)
                    self._status=result
                    self._challenges.add(offered.delivery.challenge_sha256)
                    self._sinks.add(offered.delivery.sink_ref)
                    if complete is not None:
                        self._complete=complete
                return result
            except Exception:
                self._failed=True
                raise _deny() from None
            finally:
                if type(material) is bytearray:
                    material[:]=b'\0'*len(material)

    def cluster(self):
        with self._lock:
            try:
                if self._failed or len(self._completed)!=3 or self._status.sealed:
                    raise _deny()
                with delivery._locked(self.state) as fd:
                    self._records(fd,complete=self._complete)
                    self._current(self._status)
                    self._records(fd,complete=self._complete)
                    self._current(self._status)
                return ClusterObservation(self.scope.binding,self._status.cluster_id,True,False)
            except Exception:
                self._failed=True
                raise _deny() from None
