"""Selected independent owner for a fixed native encrypted-init command.

No stock activation or process enrollment. The actual supervisor must
independently qualify the owner, dispatcher and daemon identities and
launch this in the separately owned capture process. A claim or capture
receipt is never native initialization authority.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_provider_executor as executor

CLAIM='capture-owner.claim.json'
DISPATCH='capture-owner.dispatch.json'


def _deny():
    return ValueError('Independent native capture owner unqualified; preserve target without retry')


@dataclass(frozen=True,slots=True)
class ProcessIdentity:
    pid: int
    start_ticks: int
    uid: int
    executable_device: int
    executable_inode: int
    mount_namespace_inode: int


@dataclass(frozen=True,slots=True)
class ExecutableIdentity:
    path: str
    device: int
    inode: int
    sha256: str


@dataclass(frozen=True,slots=True)
class CaptureOwner:
    operation_ref: str
    attempt_sha256: str
    command_sha256: str
    capture: executor.CaptureLease
    claim: custody.CustodyTarget
    owner: ProcessIdentity
    dispatcher: ProcessIdentity
    docker: ExecutableIdentity
    independent_owner_receipt_sha256: str
    independent_daemon_receipt_sha256: str


def observe_process(pid):
    if type(pid) is not int or pid<=0:
        raise _deny()
    path=Path('/proc')/str(pid)
    def read():
        fields=(path/'stat').read_text(encoding='ascii').rsplit(')',1)[1].split()
        executable=(path/'exe').stat()
        return ProcessIdentity(pid,int(fields[19]),path.stat().st_uid,
            executable.st_dev,executable.st_ino,(path/'ns/mnt').stat().st_ino)
    first=read()
    if read()!=first:
        raise _deny()
    return first


def _executable_identity(fd,path):
    before=os.fstat(fd)
    if not stat.S_ISREG(before.st_mode) or before.st_uid!=0 or before.st_mode&0o022:
        raise _deny()
    digest=sha256()
    os.lseek(fd,0,os.SEEK_SET)
    while True:
        chunk=os.read(fd,65536)
        if not chunk:
            break
        digest.update(chunk)
    after=os.fstat(fd)
    observed=Path(path).lstat()
    if ((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(
            after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns)
            or (observed.st_dev,observed.st_ino,observed.st_size,observed.st_mtime_ns,observed.st_ctime_ns)!=(
                after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns)):
        raise _deny()
    return ExecutableIdentity(str(path),before.st_dev,before.st_ino,digest.hexdigest())


def observe_docker():
    found=shutil.which('docker',path='/usr/bin:/bin')
    if found is None:
        raise _deny()
    path=Path(found).resolve(strict=True)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        return _executable_identity(fd,path)
    finally:
        os.close(fd)


def open_pinned_docker(expected):
    path=Path(expected.path)
    if path.resolve(strict=True)!=path:
        raise _deny()
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        if _executable_identity(fd,path)!=expected:
            raise _deny()
        return fd
    except BaseException:
        os.close(fd)
        raise


def claim_wire(owner):
    def target(value):
        return {'readiness_sha256':sha256(public.canonical(asdict(value.readiness))).hexdigest(),
            'directory_sha256':sha256(os.fsencode(value.directory)).hexdigest(),
            'identity':asdict(value.directory_identity),'recipient_fingerprints':value.recipient_fingerprints}
    binding={'operation_ref':owner.operation_ref,'attempt_sha256':owner.attempt_sha256,'command_sha256':owner.command_sha256,
        'capture':target(owner.capture.target),'durability_receipt_sha256':owner.capture.independent_durability_receipt_sha256,
        'claim':target(owner.claim),'owner':asdict(owner.owner),'dispatcher':asdict(owner.dispatcher),'docker':asdict(owner.docker),
        'independent_owner_receipt_sha256':owner.independent_owner_receipt_sha256,
        'independent_daemon_receipt_sha256':owner.independent_daemon_receipt_sha256}
    return public.canonical({'schema':'kaori.native_capture_owner.claim.v1',
        'owner_sha256':sha256(public.canonical(binding)).hexdigest(),
        'operation_ref':owner.operation_ref,'attempt_sha256':owner.attempt_sha256,
        'command_sha256':owner.command_sha256,**public.FLAGS})


@dataclass(frozen=True,slots=True)
class OwnerDispatch:
    owner_claim_sha256: str
    attempt_sha256: str
    command_sha256: str
    operation_marker: str
    dispatched_at: datetime


def dispatch_wire(value):
    return public.canonical({'schema':'kaori.native_capture_owner.dispatch.v1',
        'owner_claim_sha256':value.owner_claim_sha256,'attempt_sha256':value.attempt_sha256,
        'command_sha256':value.command_sha256,'operation_marker':value.operation_marker,
        'dispatched_at':value.dispatched_at.isoformat(),**public.FLAGS})


def dispatch_value(owner,selected,command,attempt,now):
    if (type(owner) is not CaptureOwner or owner.operation_ref!=selected.operation_ref
            or owner.attempt_sha256!=sha256(attempt).hexdigest()
            or owner.command_sha256!=sha256(public.canonical(command)).hexdigest()
            or executor.init_attempt(selected,command)!=attempt
            or type(now) is not datetime or now.utcoffset()!=timedelta(0)
            or not selected.issued<=now<selected.expires
            or command.count('KAORI_NATIVE_INIT_OPERATION='+executor.operation_marker(selected))!=1):
        raise _deny()
    return OwnerDispatch(sha256(claim_wire(owner)).hexdigest(),owner.attempt_sha256,owner.command_sha256,
        executor.operation_marker(selected),now)


def read_owner_dispatch(state,owner,selected,command,attempt):
    """Durable public dispatch boundary, not evidence the exec actually started."""
    with custody._locked_external(state,owner.claim) as fd:
        if set(os.listdir(fd))!={CLAIM,DISPATCH} or delivery._read(fd,CLAIM)!=claim_wire(owner):
            raise _deny()
        raw=delivery._read(fd,DISPATCH)
        value=dispatch_value(owner,selected,command,attempt,datetime.fromisoformat(json.loads(raw)['dispatched_at']))
        if raw!=dispatch_wire(value):
            raise _deny()
    return value


def execute_capture_owner(state,selected,capture,attempt,owner,*,clock,qualify_owner,
                          qualify_selected,qualify_capture,qualify_dispatch,read_public_digest):
    """Fixed command in selected external owner; caller must not run this inline."""
    proc=None
    fd=None
    docker_fd=None
    claimed=False
    try:
        if (
            type(owner) is not CaptureOwner or type(selected) is not executor.InitAdmission
            or type(selected.dispatch) is not admission.DispatchReceipt or type(selected.target) is not custody.CustodyTarget
            or type(capture) is not executor.CaptureLease or type(capture.target) is not custody.CustodyTarget or owner.capture!=capture
            or (capture.target.readiness,capture.target.recipient_fingerprints)!=(selected.target.readiness,selected.target.recipient_fingerprints)
            or type(selected.issued) is not datetime or selected.issued.utcoffset()!=timedelta(0)
            or selected.expires!=selected.issued+executor.WINDOW
            or owner.operation_ref!=selected.operation_ref or owner.operation_ref!=capture.operation_ref
            or owner.attempt_sha256!=sha256(attempt).hexdigest()
            or type(owner.owner) is not ProcessIdentity or type(owner.dispatcher) is not ProcessIdentity
            or owner.owner.pid==owner.dispatcher.pid or owner.owner.pid!=os.getpid()
            or observe_process(owner.owner.pid)!=owner.owner or observe_process(owner.dispatcher.pid)!=owner.dispatcher
            or type(owner.docker) is not ExecutableIdentity or observe_docker()!=owner.docker
            or any(not re.fullmatch(r'[a-f0-9]{64}',x) for x in (owner.operation_ref,owner.attempt_sha256,
                owner.command_sha256,owner.independent_owner_receipt_sha256,owner.independent_daemon_receipt_sha256))
            or owner.independent_owner_receipt_sha256==owner.independent_daemon_receipt_sha256
            or type(owner.claim) is not custody.CustodyTarget
            or owner.claim.readiness!=capture.target.readiness or owner.claim.recipient_fingerprints!=capture.target.recipient_fingerprints
            or any(owner.claim.directory==value or owner.claim.directory in value.parents or value in owner.claim.directory.parents
                for value in (state,selected.target.directory,capture.target.directory))
            or len({(value.directory_identity.device,value.directory_identity.inode) for value in
                (owner.claim,capture.target,selected.target)})!=3
            or state!=admission.PARENT/selected.dispatch.binding.project or state.resolve(strict=True)!=state
        ):
            raise _deny()
        command=executor.bound_init_plan(selected,
            read_public_digest=read_public_digest,qualify_dispatch=qualify_dispatch)
        if sha256(public.canonical(command)).hexdigest()!=owner.command_sha256 or executor.init_attempt(selected,command)!=attempt:
            raise _deny()
        fd=os.open(state,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        wire=claim_wire(owner)
        dispatched=None

        def owner_current():
            if (
                qualify_owner()!=owner or qualify_capture()!=capture or observe_process(owner.owner.pid)!=owner.owner
                or qualify_dispatch()!=selected.dispatch
            ):
                raise _deny()
            delivery._same_directory(state,fd)
            if (delivery._read(fd,executor.PENDING)!=attempt
                    or delivery._read(fd,admission.DISPATCH)!=selected.dispatch.raw
                    or executor.COMPLETE in os.listdir(fd)):
                raise _deny()
            with custody._locked_external(state,owner.claim) as claim_fd:
                names={CLAIM} if dispatched is None else {CLAIM,DISPATCH}
                if set(os.listdir(claim_fd))!=names or delivery._read(claim_fd,CLAIM)!=wire:
                    raise _deny()
                if dispatched is not None and delivery._read(claim_fd,DISPATCH)!=dispatch_wire(dispatched):
                    raise _deny()
            return capture

        def before():
            if (
                qualify_selected()!=selected or qualify_capture()!=capture or qualify_owner()!=owner
                or observe_process(owner.owner.pid)!=owner.owner or observe_process(owner.dispatcher.pid)!=owner.dispatcher
                or observe_docker()!=owner.docker
                or executor.bound_init_plan(selected,
                    read_public_digest=read_public_digest,qualify_dispatch=qualify_dispatch)!=command
            ):
                raise _deny()
            delivery._same_directory(state,fd)
            if delivery._read(fd,executor.PENDING)!=attempt or delivery._read(fd,admission.DISPATCH)!=selected.dispatch.raw:
                raise _deny()
            now=clock()
            if type(now) is not datetime or now.utcoffset()!=timedelta(0) or not selected.issued<=now<selected.expires:
                raise _deny()
            executor.require_capture_ready(state,capture,attempt)

        before()
        with custody._locked_external(state,owner.claim) as claim_fd:
            if os.listdir(claim_fd):
                raise _deny()
            delivery._create(claim_fd,CLAIM,wire)
            claimed=True
        before()
        owner_current()
        # All potentially blocking external qualification callbacks precede
        # exact executable pinning and final process/state/lease checks.
        if observe_docker()!=owner.docker:
            raise _deny()
        docker_fd=open_pinned_docker(owner.docker)
        config=os.lstat('/dev/null')
        if not stat.S_ISCHR(config.st_mode) or config.st_uid!=0 or (os.major(config.st_rdev),os.minor(config.st_rdev))!=(1,3):
            raise _deny()
        now=clock()
        if (not selected.issued<=now<selected.expires
                or observe_process(owner.owner.pid)!=owner.owner or observe_process(owner.dispatcher.pid)!=owner.dispatcher):
            raise _deny()
        delivery._same_directory(state,fd)
        if delivery._read(fd,executor.PENDING)!=attempt or delivery._read(fd,admission.DISPATCH)!=selected.dispatch.raw:
            raise _deny()
        executor.require_capture_ready(state,capture,attempt)
        now=clock()
        if (type(now) is not datetime or now.utcoffset()!=timedelta(0) or not selected.issued<=now<selected.expires
                or observe_process(owner.owner.pid)!=owner.owner or observe_process(owner.dispatcher.pid)!=owner.dispatcher):
            raise _deny()
        dispatched=dispatch_value(owner,selected,command,attempt,now)
        with custody._locked_external(state,owner.claim) as claim_fd:
            if set(os.listdir(claim_fd))!={CLAIM} or delivery._read(claim_fd,CLAIM)!=wire:
                raise _deny()
            delivery._create(claim_fd,DISPATCH,dispatch_wire(dispatched))
        # Durable dispatch timestamp precedes launch; fresh identity is
        # checked again after the potentially blocking external fsync.
        now=clock()
        if (not dispatched.dispatched_at<=now<selected.expires
                or observe_process(owner.owner.pid)!=owner.owner or observe_process(owner.dispatcher.pid)!=owner.dispatcher):
            raise _deny()
        delivery._same_directory(state,fd)
        if delivery._read(fd,executor.PENDING)!=attempt or delivery._read(fd,admission.DISPATCH)!=selected.dispatch.raw:
            raise _deny()
        executor.require_capture_ready(state,capture,attempt)
        if read_owner_dispatch(state,owner,selected,command,attempt)!=dispatched:
            raise _deny()
        now=clock()
        if (type(now) is not datetime or now.utcoffset()!=timedelta(0) or not dispatched.dispatched_at<=now<selected.expires
                or observe_process(owner.owner.pid)!=owner.owner or observe_process(owner.dispatcher.pid)!=owner.dispatcher):
            raise _deny()
        # Executable, local daemon, and exact command are independently bound.
        # No inherited Docker context, user config, shell, stdin, or retries.
        proc=subprocess.Popen(command,executable=f'/proc/self/fd/{docker_fd}',pass_fds=(docker_fd,),stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,close_fds=True,shell=False,start_new_session=True,
            env={'PATH':'/usr/bin:/bin','LC_ALL':'C','DOCKER_HOST':'unix:///var/run/docker.sock',
                 'DOCKER_CONFIG':'/dev/null'})
        if proc.stdout is None:
            raise _deny()

        def returncode():
            try:
                return proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                return None

        result=executor.capture_owned_stream(state,capture,attempt,proc.stdout.fileno(),
            qualify_capture=owner_current,read_returncode=returncode)
        owner_current()
        executor._read_capture(state,capture,attempt,result)
        return result
    except BaseException as exc:
        if claimed:
            executor.refuse_capture(state,capture,attempt)
        if not isinstance(exc,Exception):
            raise
        raise _deny() from None
    finally:
        # Never claim native daemon cessation from a CLI process or
        # automatically retry/kill a potentially accepted initialization.
        if proc is not None and proc.stdout is not None:
            proc.stdout.close()
        if docker_fd is not None:
            os.close(docker_fd)
        if fd is not None:
            os.close(fd)
