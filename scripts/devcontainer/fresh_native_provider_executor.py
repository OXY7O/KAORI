"""Guarded fixed provider command adapters; no stock installer entrypoint.

Actual selected controller must supply independently qualified native identity,
external escrow, fresh approval and daemon-owned command completion readback.
A failed/uncertain mutation remains held, with no automatic retry.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_unseal_quorum as quorum

PENDING='fresh-init-executor.pending.json'
COMPLETE='fresh-init-executor.complete.json'
MAX_OUTPUT=32768
WINDOW=timedelta(seconds=90)


def _deny():
    return ValueError('Native provider executor unqualified; preserve target and custody without retry')


@dataclass(frozen=True,slots=True)
class InitAdmission:
    dispatch: admission.DispatchReceipt
    target: custody.CustodyTarget
    operation_ref: str
    issued: datetime
    expires: datetime


@dataclass(frozen=True,slots=True)
class NativeInitCompletion:
    attempt_sha256: str
    ciphertext_output_sha256: str
    observation: quorum.SealObservation
    daemon_receipt_sha256: str


def _unique(pairs):
    result={}
    for name,value in pairs:
        if name in result:
            raise _deny()
        result[name]=value
    return result


def _b64(value):
    if type(value) is not str or not 1<=len(value)<=custody.MAX_PACKET*2:
        raise _deny()
    raw=base64.b64decode(value,validate=True)
    if not 0<len(raw)<=custody.MAX_PACKET or base64.b64encode(raw).decode('ascii')!=value:
        raise _deny()
    return raw


def parse_encrypted_init_output(raw,target):
    """Normalize only the expected native CLI JSON, independently verify all packets."""
    try:
        if type(raw) is not bytes or not 0<len(raw)<=MAX_OUTPUT or type(target) is not custody.CustodyTarget:
            raise _deny()
        data=json.loads(raw,object_pairs_hook=_unique)
        required={'unseal_keys_b64','unseal_shares','unseal_threshold','root_token'}
        optional={'unseal_keys_hex','recovery_keys_b64','recovery_keys_hex','recovery_keys_shares','recovery_keys_threshold'}
        if (
            type(data) is not dict or not required<=set(data)<=required|optional
            or type(data['unseal_shares']) is not int or data['unseal_shares']!=5
            or type(data['unseal_threshold']) is not int or data['unseal_threshold']!=3
            or type(data['unseal_keys_b64']) is not list or len(data['unseal_keys_b64'])!=5
            or any(data.get(key) not in (None,[]) for key in ('recovery_keys_b64','recovery_keys_hex'))
            or any(type(data.get(key,0)) is not int or data.get(key,0)!=0 for key in ('recovery_keys_shares','recovery_keys_threshold'))
        ):
            raise _deny()
        shares=tuple(_b64(x) for x in data['unseal_keys_b64'])
        if 'unseal_keys_hex' in data:
            alternate=data['unseal_keys_hex']
            if type(alternate) is not list or len(alternate)!=5:
                raise _deny()
            for value,encoded,ciphertext in zip(alternate,data['unseal_keys_b64'],shares,strict=True):
                if value not in (encoded,ciphertext.hex()):
                    raise _deny()
        ciphertexts=(*shares,_b64(data['root_token']))
        if len(set(ciphertexts))!=6 or len(target.recipient_fingerprints)!=6:
            raise _deny()
        for value,key in zip(ciphertexts,target.recipient_fingerprints,strict=True):
            custody.inspect_ciphertext(value,key)
        return ciphertexts
    except Exception:
        raise _deny() from None


def execute_encrypted_init(state,selected,*,clock,qualify_before,qualify_target,qualify_dispatch,read_public_digest,qualify_completion):
    """Exactly one fixed native command and ciphertext custody; never retry."""
    try:
        if (
            type(selected) is not InitAdmission or type(selected.dispatch) is not admission.DispatchReceipt
            or type(selected.target) is not custody.CustodyTarget
            or selected.target.readiness.binding!=selected.dispatch.binding
            or state!=admission.PARENT/selected.dispatch.binding.project or state.resolve(strict=True)!=state
            or not re.fullmatch(r'[a-f0-9]{64}',selected.operation_ref)
            or type(selected.issued) is not datetime or selected.issued.utcoffset()!=timedelta(0)
            or selected.expires!=selected.issued+WINDOW
        ):
            raise _deny()
        dispatch,target=selected.dispatch,selected.target

        def before():
            if qualify_before()!=selected or qualify_dispatch()!=dispatch or qualify_target()!=target:
                raise _deny()
            now=clock()
            if type(now) is not datetime or now.utcoffset()!=timedelta(0) or not selected.issued<=now<selected.expires:
                raise _deny()

        before()
        custody._external_current(state,target)
        command=admission.encrypted_init_plan(dispatch,target.readiness,read_public_digest=read_public_digest,
            qualify_dispatch=qualify_dispatch)
        attempt=public.canonical({'schema':'kaori.native_init_executor.pending.v1',
            'dispatch_sha256':sha256(dispatch.raw).hexdigest(),'operation_ref':selected.operation_ref,
            'command_sha256':sha256(public.canonical(command)).hexdigest(),
            'issued_at':selected.issued.isoformat(),'expires_at':selected.expires.isoformat(),**public.FLAGS})
        attempt_sha=sha256(attempt).hexdigest()
        with delivery._locked(state) as fd, custody._locked_external(state,target) as external:
            if os.listdir(external) or delivery._read(fd,admission.DISPATCH)!=dispatch.raw or {PENDING,COMPLETE,custody.PENDING,custody.COMPLETE}.intersection(os.listdir(fd)):
                raise _deny()
            before()
            delivery._create(fd,PENDING,attempt)
            if admission.encrypted_init_plan(dispatch,target.readiness,read_public_digest=read_public_digest,
                    qualify_dispatch=qualify_dispatch)!=command:
                raise _deny()
            before()
            custody._external_current(state,target,external)
            if os.listdir(external) or delivery._read(fd,PENDING)!=attempt or delivery._read(fd,admission.DISPATCH)!=dispatch.raw:
                raise _deny()
            if not selected.issued<=clock()<selected.expires:
                raise _deny()
            result=subprocess.run(command,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                timeout=30,check=False,shell=False)
            if result.returncode!=0:
                raise _deny()
            ciphertexts=parse_encrypted_init_output(result.stdout,target)
            output_sha=sha256(result.stdout).hexdigest()
            observed=qualify_completion(attempt_sha,output_sha)
            expected=quorum.SealObservation(dispatch.binding,True,0,'',None)
            if (
                type(observed) is not NativeInitCompletion or observed.attempt_sha256!=attempt_sha
                or observed.ciphertext_output_sha256!=output_sha or observed.observation!=expected
                or not re.fullmatch(r'[a-f0-9]{64}',observed.daemon_receipt_sha256)
                or delivery._read(fd,PENDING)!=attempt
            ):
                raise _deny()

        def after():
            # The launch approval's clock controls mutation, not preservation.
            # Once started, never discard valid ciphertext merely due to clock expiry.
            if qualify_completion(attempt_sha,output_sha)!=observed or qualify_dispatch()!=dispatch or qualify_target()!=target:
                raise _deny()
            fd=os.open(state,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                delivery._same_directory(state,fd)
                if delivery._read(fd,PENDING)!=attempt or delivery._read(fd,admission.DISPATCH)!=dispatch.raw:
                    raise _deny()
            finally:
                os.close(fd)
            return dispatch

        saved=custody.preserve_ciphertext(state,dispatch,target,ciphertexts,qualify_target=qualify_target,
            qualify_dispatch=after)
        with delivery._locked(state) as fd:
            after()
            recovered=delivery._read(fd,custody.COMPLETE)
            completed=public.canonical({'schema':'kaori.native_init_executor.complete.v1',
                'attempt_sha256':attempt_sha,'custody_complete_sha256':sha256(recovered).hexdigest(),
                'native_completion':asdict(observed),**public.FLAGS})
            if delivery._read(fd,PENDING)!=attempt:
                raise _deny()
            delivery._create(fd,COMPLETE,completed)
            after()
            if delivery._read(fd,COMPLETE)!=completed or delivery._read(fd,custody.COMPLETE)!=recovered:
                raise _deny()
            os.unlink(PENDING,dir_fd=fd)
            os.fsync(fd)
        return saved
    except Exception:
        raise _deny() from None


@dataclass(frozen=True,slots=True)
class NativeUnsealCompletion:
    attempt_sha256: str
    observation: quorum.SealObservation
    daemon_receipt_sha256: str


class NativeUnsealCommand:
    """Fixed provider-local unseal via protected JSON stdin; no token or argv key.

    Called under the quorum's exact canonical state lock. Qualifiers must be
    independently bound and must not recursively acquire that same lock.
    """
    def __init__(self,state,scope,*,clock,qualify_scope,qualify_share,qualify_init,observe,qualify_stopped):
        if (
            type(scope) is not quorum.UnsealScope or state!=admission.PARENT/scope.binding.project
            or state.resolve(strict=True)!=state
        ):
            raise _deny()
        self.state,self.scope=state,scope
        self.clock,self.qualify_scope,self.qualify_share,self.qualify_init=clock,qualify_scope,qualify_share,qualify_init
        self.observe,self.qualify_stopped=observe,qualify_stopped

    def __call__(self,slot,material):
        frame=None
        fd=None
        try:
            if type(slot) is not int or slot not in self.scope.quorum or type(material) is not bytearray or len(material)!=33:
                raise _deny()
            offered=self.qualify_share(slot)
            scope_sha=sha256(public.canonical(asdict(self.scope))).hexdigest()
            if type(offered) is not quorum.ShareAdmission or offered.scope_sha256!=scope_sha or offered.delivery.slot!=slot:
                raise _deny()
            before=quorum._valid_observation(self.observe(),self.scope.binding)
            if not before.sealed or before.progress!=self.scope.quorum.index(slot):
                raise _deny()
            init=self.qualify_init()
            data=json.loads(init,object_pairs_hook=_unique)
            if (
                type(init) is not bytes or public.canonical(data)!=init
                or data.get('schema')!='kaori.native_init_executor.complete.v1'
                or data.get('custody_complete_sha256')!=self.scope.custody_complete_sha256
                or data.get('native_completion',{}).get('observation')!=asdict(quorum.SealObservation(self.scope.binding,True,0,'',None))
                or any(data.get(key) is not value for key,value in public.FLAGS.items())
            ):
                raise _deny()
            fd=os.open(self.state,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            delivery._same_directory(self.state,fd)
            attempt=public.canonical({'schema':'kaori.native_unseal.attempt.v1','scope_sha256':scope_sha,
                'slot':slot,'delivery':asdict(offered.delivery),'issued_at':offered.issued.isoformat(),
                'expires_at':offered.expires.isoformat(),'before':asdict(before),**public.FLAGS})
            attempt_sha=sha256(attempt).hexdigest()
            name=f'fresh-native-unseal-command-{slot}.dispatch'
            marker=public.canonical({'schema':'kaori.native_unseal_command.dispatch.v1','attempt_sha256':attempt_sha,**public.FLAGS})

            def current(expected,claimed):
                if (
                    self.qualify_scope()!=self.scope or self.qualify_share(slot)!=offered or self.qualify_init()!=init
                    or quorum._valid_observation(self.observe(),self.scope.binding)!=expected
                ):
                    raise _deny()
                delivery._same_directory(self.state,fd)
                if (
                    PENDING in os.listdir(fd) or delivery._read(fd,COMPLETE)!=init
                    or sha256(delivery._read(fd,admission.DISPATCH)).hexdigest()!=self.scope.dispatch_sha256
                    or sha256(delivery._read(fd,custody.COMPLETE)).hexdigest()!=self.scope.custody_complete_sha256
                    or delivery._read(fd,quorum.PENDING)!=attempt
                    or (claimed and delivery._read(fd,name)!=marker) or (not claimed and name in os.listdir(fd))
                ):
                    raise _deny()
                now=self.clock()
                if type(now) is not datetime or now.utcoffset()!=timedelta(0) or not offered.issued<=now<offered.expires:
                    raise _deny()

            current(before,False)
            delivery._create(fd,name,marker)
            current(before,True)
            # A Shamir 32-byte root key uses 33-byte original shares; the
            # pinned emitted/decrypted representation still needs real UAT.
            frame=bytearray(public.canonical({'key':base64.b64encode(material).decode('ascii')}))
            command=['docker','exec','-i',self.scope.binding.provider_container,'env',
                *sum((['-u',key] for key in ('BAO_TOKEN','VAULT_TOKEN','BAO_SKIP_VERIFY','VAULT_SKIP_VERIFY',
                    'BAO_CAPATH','VAULT_CAPATH','BAO_TLS_SERVER_NAME','VAULT_TLS_SERVER_NAME','BAO_ADDR','VAULT_ADDR',
                    'BAO_CACERT','VAULT_CACERT','BAO_NAMESPACE','VAULT_NAMESPACE','BAO_CLIENT_CERT','BAO_CLIENT_KEY',
                    'VAULT_CLIENT_CERT','VAULT_CLIENT_KEY','HTTPS_PROXY','HTTP_PROXY','ALL_PROXY',
                    'https_proxy','http_proxy','all_proxy')),[]),
                'NO_PROXY=secret-store','no_proxy=secret-store','BAO_MAX_RETRIES=0','VAULT_MAX_RETRIES=0',
                'BAO_ADDR=https://secret-store:8200','BAO_CACERT=/openbao/config/tls/ca.crt',
                'bao','write','-format=json','sys/unseal','-']
            current(before,True)
            result=subprocess.run(command,input=frame,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                timeout=30,check=False,shell=False)
            frame[:]=b'\0'*len(frame)
            if result.returncode!=0:
                raise _deny()
            stopped=self.qualify_stopped(attempt_sha)
            if (
                type(stopped) is not NativeUnsealCompletion or stopped.attempt_sha256!=attempt_sha
                or not re.fullmatch(r'[a-f0-9]{64}',stopped.daemon_receipt_sha256)
            ):
                raise _deny()
            value=quorum._valid_observation(stopped.observation,self.scope.binding)
            current(value,True)
            if self.qualify_stopped(attempt_sha)!=stopped:
                raise _deny()
            current(value,True)
            return value
        except Exception:
            raise _deny() from None
        finally:
            if frame is not None:
                frame[:]=b'\0'*len(frame)
            if fd is not None:
                os.close(fd)
