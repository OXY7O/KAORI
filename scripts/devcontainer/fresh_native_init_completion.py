"""Independent signed native init completion from capture + daemon + seal.

The observer is separately enrolled; this source does not enroll or start
a supervisor. All checks use exact existing public receipts, and the
read-only provider status is not a grant. No raw stdout or material
enters the receipt.
"""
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
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_capture_owner as owner
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_daemon_observer as daemon
from scripts.devcontainer import fresh_native_provider_executor as executor
from scripts.devcontainer import fresh_native_unseal_quorum as quorum
from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope

RECEIPT='native-init-observer.signed.json'
COMMITTED='native-init-observer.committed.json'
REFUSED='native-init-observer.refused.json'


def _deny():
    return ValueError('Independent native initialization completion unqualified; preserve target')


@dataclass(frozen=True,slots=True)
class CompletionObserver:
    capture_owner: owner.CaptureOwner
    daemon: daemon.DaemonIdentity
    observer: owner.ProcessIdentity
    pin: str
    enrollment_sha256: str
    receipt: custody.CustodyTarget


def read_seal_status(selected,command,daemon_identity,*,docker,qualify_daemon,qualify_dispatch,read_public_digest):
    """Fixed provider-local read-only status; exact daemon/provider readback."""
    try:
        if (qualify_daemon()!=daemon_identity or daemon.observe_local_daemon(docker)!=daemon_identity
                or executor.bound_init_plan(selected,read_public_digest=read_public_digest,qualify_dispatch=qualify_dispatch)!=command):
            raise _deny()
        binding=selected.dispatch.binding
        def provider():
            value=daemon._get_exact(daemon_identity,'/containers/'+binding.provider_container+'/json')
            if value.get('Id')!=binding.provider_container or value.get('Image')!=binding.provider_image or value.get('State',{}).get('Running') is not True:
                raise _deny()
        provider()
        if command[:4]!=['docker','exec',binding.provider_container,'env'] or command.count('bao')!=1:
            raise _deny()
        prefix=[item for item in command[:command.index('bao')] if not item.startswith('KAORI_NATIVE_INIT_OPERATION=')]
        fd=owner.open_pinned_docker(docker)
        try:
            completed=subprocess.run([*prefix,'bao','status','-format=json'],executable=f'/proc/self/fd/{fd}',pass_fds=(fd,),
                env={'PATH':'/usr/bin:/bin','LC_ALL':'C','DOCKER_HOST':'unix://'+daemon.SOCKET,'DOCKER_CONFIG':'/dev/null'},
                stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,shell=False,timeout=10,check=False)
            if type(completed.stdout) is not bytes or not 0<len(completed.stdout)<=4096:
                raise _deny()
            observed=quorum.seal_observation(binding,json.loads(completed.stdout),completed.returncode)
        finally:
            os.close(fd)
        provider()
        if (qualify_daemon()!=daemon_identity or daemon.observe_local_daemon(docker)!=daemon_identity
                or executor.bound_init_plan(selected,read_public_digest=read_public_digest,qualify_dispatch=qualify_dispatch)!=command):
            raise _deny()
        return observed
    except Exception:
        raise _deny() from None


def _validate(state,selected,capture,result,command,attempt,scope):
    if (
        type(scope) is not CompletionObserver or type(scope.capture_owner) is not owner.CaptureOwner
        or type(scope.daemon) is not daemon.DaemonIdentity or type(scope.observer) is not owner.ProcessIdentity
        or type(scope.receipt) is not custody.CustodyTarget or type(result) is not executor.CapturedOutput
        or scope.capture_owner.capture!=capture or scope.capture_owner.attempt_sha256!=sha256(attempt).hexdigest()
        or scope.capture_owner.command_sha256!=sha256(public.canonical(command)).hexdigest()
        or scope.observer.pid in {scope.capture_owner.owner.pid,scope.capture_owner.dispatcher.pid}
        or not re.fullmatch(r'[a-f0-9]{64}',scope.pin) or not re.fullmatch(r'[a-f0-9]{64}',scope.enrollment_sha256)
        or scope.enrollment_sha256 in {scope.capture_owner.independent_owner_receipt_sha256,scope.capture_owner.independent_daemon_receipt_sha256}
        or scope.receipt.readiness!=capture.target.readiness or scope.receipt.recipient_fingerprints!=capture.target.recipient_fingerprints
        or any(scope.receipt.directory==target or scope.receipt.directory in target.parents or target in scope.receipt.directory.parents
            for target in (state,selected.target.directory,capture.target.directory,scope.capture_owner.claim.directory))
        or len({(target.directory_identity.device,target.directory_identity.inode) for target in
            (scope.receipt,selected.target,capture.target,scope.capture_owner.claim)})!=4
        or executor.init_attempt(selected,command)!=attempt or result.returncode!=0
    ):
        raise _deny()


def _payload(state,selected,capture,result,command,attempt,scope,*,clock,qualify_observer,qualify_owner,
             qualify_capture,qualify_daemon,qualify_attempt,qualify_dispatch,read_public_digest,read_daemon,read_seal):
    _validate(state,selected,capture,result,command,attempt,scope)
    def current():
        if (
            qualify_observer()!=scope or qualify_owner()!=scope.capture_owner or qualify_capture()!=capture
            or qualify_daemon()!=scope.daemon or qualify_attempt()!=attempt or qualify_dispatch()!=selected.dispatch
            or executor.bound_init_plan(selected,read_public_digest=read_public_digest,qualify_dispatch=qualify_dispatch)!=command
        ):
            raise _deny()
        fd=os.open(state,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            delivery._same_directory(state,fd)
            if delivery._read(fd,executor.PENDING)!=attempt or delivery._read(fd,admission.DISPATCH)!=selected.dispatch.raw:
                raise _deny()
        finally:
            os.close(fd)
        executor._read_capture(state,capture,attempt,result)
        return owner.read_owner_dispatch(state,scope.capture_owner,selected,command,attempt)
    dispatched=current()
    evidence=read_daemon()
    seal=read_seal()
    binding=selected.dispatch.binding
    expected=quorum.SealObservation(binding,True,0,'',None)
    def nanos(value):
        delta=value-datetime(1970,1,1,tzinfo=value.tzinfo)
        return ((delta.days*86400+delta.seconds)*1_000_000+delta.microseconds)*1000
    if (
        type(evidence) is not daemon.ExecEvidence or evidence.attempt_sha256!=sha256(attempt).hexdigest()
        or evidence.command_sha256!=scope.capture_owner.command_sha256
        or evidence.owner_dispatch_sha256!=sha256(owner.dispatch_wire(dispatched)).hexdigest()
        or evidence.daemon_sha256!=sha256(public.canonical(asdict(scope.daemon))).hexdigest()
        or (evidence.provider_container,evidence.provider_image)!=(binding.provider_container,binding.provider_image)
        or evidence.returncode!=0 or not re.fullmatch(r'[a-f0-9]{64}',evidence.exec_id)
        or any(type(value) is not int for value in (evidence.created_ns,evidence.started_ns,evidence.stopped_ns))
        or not nanos(dispatched.dispatched_at)<=evidence.created_ns<=evidence.started_ns<nanos(selected.expires)
        or not evidence.started_ns<=evidence.stopped_ns<=nanos(selected.issued+timedelta(seconds=180))
        or type(seal) is not quorum.SealObservation or seal!=expected or read_daemon()!=evidence or read_seal()!=expected or current()!=dispatched
    ):
        raise _deny()
    observed_at=clock()
    if type(observed_at) is not datetime or observed_at.utcoffset()!=timedelta(0) or evidence.stopped_ns>nanos(observed_at):
        raise _deny()
    return {'schema':'kaori.native_init_completion_observer.v1','attempt_sha256':sha256(attempt).hexdigest(),
        'project':binding.project,'source':binding.source,'operation_ref':selected.operation_ref,
        'observer_enrollment_sha256':scope.enrollment_sha256,'observer_pin':scope.pin,
        'owner_claim_sha256':sha256(owner.claim_wire(scope.capture_owner)).hexdigest(),
        'capture_receipt_sha256':sha256(executor._capture_wire(result)).hexdigest(),
        'output_sha256':result.output_sha256,'ciphertext_sha256':result.ciphertext_sha256,
        'daemon_exec':asdict(evidence),'seal':asdict(expected),**public.FLAGS}


def _committed(attempt,wire):
    return public.canonical({'schema':'kaori.native_init_completion_observer.committed.v1',
        'attempt_sha256':sha256(attempt).hexdigest(),'signed_receipt_sha256':sha256(wire).hexdigest(),**public.FLAGS})


def _completion(selected,result,attempt,wire):
    return executor.NativeInitCompletion(sha256(attempt).hexdigest(),result.output_sha256,
        quorum.SealObservation(selected.dispatch.binding,True,0,'',None),sha256(wire).hexdigest())


def _refuse_publication(state,scope,attempt,wire):
    raw=public.canonical({'schema':'kaori.native_init_completion_observer.refused.v1',
        'attempt_sha256':sha256(attempt).hexdigest(),'expected_receipt_sha256':sha256(wire).hexdigest(),**public.FLAGS})
    with custody._locked_external(state,scope.receipt) as fd:
        if COMMITTED in os.listdir(fd):
            return
        if REFUSED not in os.listdir(fd):
            delivery._create(fd,REFUSED,raw)
        if delivery._read(fd,REFUSED)!=raw:
            raise _deny()


def publish_completion(state,selected,capture,result,command,attempt,scope,*,sign,**qualifiers):
    if owner.observe_process(os.getpid())!=scope.observer:
        raise _deny()
    payload=_payload(state,selected,capture,result,command,attempt,scope,**qualifiers)
    signature=sign(public.canonical(payload))
    if type(signature) is not bytes or len(signature)!=64:
        raise _deny()
    wire=public.canonical({'payload':payload,'signature':signature.hex()})
    if public.canonical(_verify_envelope(wire,bytes.fromhex(scope.pin)))!=public.canonical(payload):
        raise _deny()
    if _payload(state,selected,capture,result,command,attempt,scope,**qualifiers)!=payload or owner.observe_process(os.getpid())!=scope.observer:
        raise _deny()
    started=False
    try:
        with custody._locked_external(state,scope.receipt) as fd:
            if os.listdir(fd):
                raise _deny()
            started=True
            delivery._create(fd,RECEIPT,wire)
        # Mandatory independent qualification after provisional publication,
        # outside the receipt lock. Only then may final commitment be made.
        if _payload(state,selected,capture,result,command,attempt,scope,**qualifiers)!=payload or owner.observe_process(os.getpid())!=scope.observer:
            raise _deny()
        with custody._locked_external(state,scope.receipt) as fd:
            if set(os.listdir(fd))!={RECEIPT} or delivery._read(fd,RECEIPT)!=wire:
                raise _deny()
            delivery._create(fd,COMMITTED,_committed(attempt,wire))
        return _completion(selected,result,attempt,wire)
    except BaseException as exc:
        if started:
            _refuse_publication(state,scope,attempt,wire)
        if not isinstance(exc,Exception):
            raise
        raise _deny() from None


def read_completion(state,selected,capture,result,command,attempt,scope,**qualifiers):
    with custody._locked_external(state,scope.receipt) as fd:
        if set(os.listdir(fd))!={RECEIPT,COMMITTED}:
            raise _deny()
        wire=delivery._read(fd,RECEIPT)
        if delivery._read(fd,COMMITTED)!=_committed(attempt,wire):
            raise _deny()
    expected=_payload(state,selected,capture,result,command,attempt,scope,**qualifiers)
    if public.canonical(_verify_envelope(wire,bytes.fromhex(scope.pin)))!=public.canonical(expected):
        raise _deny()
    if _payload(state,selected,capture,result,command,attempt,scope,**qualifiers)!=expected:
        raise _deny()
    with custody._locked_external(state,scope.receipt) as fd:
        if (set(os.listdir(fd))!={RECEIPT,COMMITTED} or delivery._read(fd,RECEIPT)!=wire
                or delivery._read(fd,COMMITTED)!=_committed(attempt,wire)):
            raise _deny()
    return _completion(selected,result,attempt,wire)
