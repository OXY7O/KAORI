"""Selected independent unseal observer; no provider mutation or stock activation."""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_capture_owner as owner
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_daemon_observer as daemon
from scripts.devcontainer import fresh_native_provider_executor as executor
from scripts.devcontainer import fresh_native_unseal_quorum as quorum
from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope

RECEIPT='unseal-observer.signed.json'
COMMITTED='unseal-observer.committed.json'


def _deny():
    return ValueError('Independent native unseal completion unqualified; preserve target without retry')


@dataclass(frozen=True,slots=True)
class UnsealObserver:
    scope: quorum.UnsealScope
    slot: int
    dispatcher: owner.ProcessIdentity
    observer: owner.ProcessIdentity
    docker: owner.ExecutableIdentity
    daemon: daemon.DaemonIdentity
    pin: str
    enrollment_sha256: str
    custody_target: custody.CustodyTarget
    receipt: custody.CustodyTarget


def read_seal(binding,docker,identity,*,qualify_daemon):
    """Bound read-only provider status, with no ambient Docker or token context."""
    try:
        def provider():
            row=daemon._get_exact(identity,'/containers/'+binding.provider_container+'/json')
            if (row.get('Id'),row.get('Image'),row.get('State',{}).get('Running'))!=(binding.provider_container,binding.provider_image,True):
                raise _deny()
            if qualify_daemon()!=identity or daemon.observe_local_daemon(docker)!=identity:
                raise _deny()
        provider()
        command=['docker','exec',binding.provider_container,'env',
            *sum((['-u',key] for key in ('BAO_TOKEN','VAULT_TOKEN','BAO_SKIP_VERIFY','VAULT_SKIP_VERIFY',
                'BAO_CAPATH','VAULT_CAPATH','BAO_TLS_SERVER_NAME','VAULT_TLS_SERVER_NAME','BAO_ADDR','VAULT_ADDR',
                'BAO_CACERT','VAULT_CACERT','BAO_NAMESPACE','VAULT_NAMESPACE','BAO_CLIENT_CERT','BAO_CLIENT_KEY',
                'VAULT_CLIENT_CERT','VAULT_CLIENT_KEY','HTTPS_PROXY','HTTP_PROXY','ALL_PROXY',
                'https_proxy','http_proxy','all_proxy')),[]),
            'NO_PROXY=secret-store','no_proxy=secret-store','BAO_MAX_RETRIES=0','VAULT_MAX_RETRIES=0',
            'BAO_ADDR=https://secret-store:8200','BAO_CACERT=/openbao/config/tls/ca.crt','bao','status','-format=json']
        fd=owner.open_pinned_docker(docker)
        try:
            result=subprocess.run(command,executable=f'/proc/self/fd/{fd}',pass_fds=(fd,),
                env={'PATH':'/usr/bin:/bin','LC_ALL':'C','DOCKER_HOST':'unix://'+daemon.SOCKET,'DOCKER_CONFIG':'/dev/null'},
                stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10,check=False,shell=False)
            if type(result.stdout) is not bytes or not 0<len(result.stdout)<=4096:
                raise _deny()
            observation=quorum.seal_observation(binding,json.loads(result.stdout),result.returncode)
        finally:
            os.close(fd)
        provider()
        return observation
    except Exception:
        raise _deny() from None


def _payload(state,selected,offer,before,ended,*,clock,qualify_observer,qualify_scope,qualify_share,qualify_daemon):
    if (type(selected) is not UnsealObserver or selected.slot!=offer.delivery.slot
            or selected.observer.pid==selected.dispatcher.pid
            or not re.fullmatch(r'[a-f0-9]{64}',selected.pin)
            or not re.fullmatch(r'[a-f0-9]{64}',selected.enrollment_sha256)
            or type(selected.receipt) is not custody.CustodyTarget or type(selected.custody_target) is not custody.CustodyTarget
            or selected.receipt.readiness!=selected.scope.readiness or selected.custody_target.readiness!=selected.scope.readiness
            or selected.receipt.recipient_fingerprints!=selected.custody_target.recipient_fingerprints
            or selected.receipt.directory==selected.custody_target.directory
            or selected.receipt.directory in selected.custody_target.directory.parents
            or selected.custody_target.directory in selected.receipt.directory.parents
            or (selected.receipt.directory_identity.device,selected.receipt.directory_identity.inode)==
                (selected.custody_target.directory_identity.device,selected.custody_target.directory_identity.inode)):
        raise _deny()
    def current():
        now=clock()
        if (type(now) is not datetime or now.utcoffset()!=timedelta(0) or not ended<=now<offer.expires
                or qualify_observer()!=selected or qualify_scope()!=selected.scope
                or qualify_share(selected.slot)!=offer or qualify_daemon()!=selected.daemon
                or owner.observe_process(selected.dispatcher.pid)!=selected.dispatcher
                or owner.observe_process(selected.observer.pid)!=selected.observer):
            raise _deny()
        custody._external_current(state,selected.custody_target)
        custody._external_current(state,selected.receipt)
        return executor.read_unseal_dispatch(state,selected.scope,offer,before)
    dispatch=current()
    evidence=daemon.readback_unseal(state,selected.scope,offer,before,selected.daemon,ended,
        clock=clock,qualify_scope=qualify_scope,qualify_share=qualify_share,qualify_daemon=qualify_daemon)
    attempt=executor.unseal_attempt(selected.scope,offer,before)
    digest=sha256(attempt).hexdigest()
    if (type(evidence) is not daemon.ExecEvidence or evidence.attempt_sha256!=digest
            or evidence.command_sha256!=sha256(public.canonical(executor.bound_unseal_plan(selected.scope,digest))).hexdigest()
            or evidence.owner_dispatch_sha256!=sha256(dispatch[0]).hexdigest()
            or evidence.daemon_sha256!=sha256(public.canonical(asdict(selected.daemon))).hexdigest()
            or (evidence.provider_container,evidence.provider_image)!=(selected.scope.binding.provider_container,selected.scope.binding.provider_image)
            or evidence.returncode!=0):
        raise _deny()
    after=read_seal(selected.scope.binding,selected.docker,selected.daemon,qualify_daemon=qualify_daemon)
    index=selected.scope.quorum.index(selected.slot)
    if index<2:
        if not after.sealed or after.progress!=index+1 or (index and after.nonce!=before.nonce):
            raise _deny()
    elif after.sealed:
        raise _deny()
    quorum._valid_observation(after,selected.scope.binding)
    if current()!=dispatch:
        raise _deny()
    # Bind every independently observed field, including the exact command/slot.
    return {'schema':'kaori.native_unseal_completion_observer.v1','scope_sha256':offer.scope_sha256,
        'slot':selected.slot,'attempt_sha256':evidence.attempt_sha256,
        'observer_pin':selected.pin,'observer_enrollment_sha256':selected.enrollment_sha256,
        'observer':asdict(selected.observer),'dispatcher':asdict(selected.dispatcher),
        'daemon_exec':asdict(evidence),'seal':asdict(after),**public.FLAGS}


def _committed(wire):
    return public.canonical({'schema':'kaori.native_unseal_completion_observer.committed.v1',
        'signed_receipt_sha256':sha256(wire).hexdigest(),**public.FLAGS})


def publish(state,selected,offer,before,ended,*,sign,**qualifiers):
    if owner.observe_process(os.getpid())!=selected.observer:
        raise _deny()
    expected=_payload(state,selected,offer,before,ended,**qualifiers)
    signature=sign(public.canonical(expected))
    if type(signature) is not bytes or len(signature)!=64:
        raise _deny()
    wire=public.canonical({'payload':expected,'signature':signature.hex()})
    if public.canonical(_verify_envelope(wire,bytes.fromhex(selected.pin)))!=public.canonical(expected):
        raise _deny()
    with custody._locked_external(state,selected.receipt) as fd:
        if os.listdir(fd):
            raise _deny()
        delivery._create(fd,RECEIPT,wire)
    if _payload(state,selected,offer,before,ended,**qualifiers)!=expected or owner.observe_process(os.getpid())!=selected.observer:
        raise _deny()
    with custody._locked_external(state,selected.receipt) as fd:
        if set(os.listdir(fd))!={RECEIPT} or delivery._read(fd,RECEIPT)!=wire:
            raise _deny()
        delivery._create(fd,COMMITTED,_committed(wire))
    return sha256(wire).hexdigest()


def read_completion(state,selected,offer,before,ended,**qualifiers):
    def read():
        with custody._locked_external(state,selected.receipt) as fd:
            if set(os.listdir(fd))!={RECEIPT,COMMITTED}:
                raise _deny()
            wire=delivery._read(fd,RECEIPT)
            if delivery._read(fd,COMMITTED)!=_committed(wire):
                raise _deny()
            return wire
    wire=read()
    expected=_payload(state,selected,offer,before,ended,**qualifiers)
    if (public.canonical(_verify_envelope(wire,bytes.fromhex(selected.pin)))!=public.canonical(expected)
            or _payload(state,selected,offer,before,ended,**qualifiers)!=expected or read()!=wire):
        raise _deny()
    seal=expected['seal']
    observation=quorum.SealObservation(selected.scope.binding,seal['sealed'],seal['progress'],seal['nonce'],seal['cluster_id'])
    return executor.NativeUnsealCompletion(expected['attempt_sha256'],observation,sha256(wire).hexdigest())
