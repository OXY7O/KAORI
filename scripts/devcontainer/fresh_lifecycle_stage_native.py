"""Fresh native public stage guard, bound to the existing operator and lifecycle."""
from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from scripts.devcontainer import fresh_lifecycle_decision as decision
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_custody_exchange as exchange
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_custody_records as records
from scripts.devcontainer import fresh_native_custody_retirement as finish
from scripts.devcontainer.portable_worker_custody_setup import _read_private

STAGES = Path('/run/kaori/fresh-lifecycle-exchange')
ROOT = Path('/workspace/kaori')


def _deny():
    return ValueError('Fresh native stage unqualified; preserve target')


def _file(path, size=None):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode) or info.st_uid != 1000 or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
        or (size is not None and info.st_size != size)
    ):
        raise _deny()


def _qualify_markers(state, binding, stage, services):
    expected = (binding.source + '\n').encode('ascii')
    if (
        not public.valid(binding)
        or _read_private(state / 'prepared-source', 128) != expected
    ):
        raise _deny()
    _file(state / 'native-preinit', 0)
    _file(state / 'wizard-bootstrap-attempted', 0)
    if stage == 'virgin-schema':
        if (
            services != {'db', 'redis', 'secret-store'}
            or any(os.path.lexists(state / name) for name in (
                'native-schema-ready', 'installed-source', 'cluster-id',
                'native-local-recovery-verified', records.PUBLICATION_VERIFIED,
            ))
            or not (state / 'startup').is_dir() or (state / 'startup').is_symlink()
            or any((state / 'startup').iterdir())
        ):
            raise _deny()
        _file(state / 'postgres-runtime.input')
    elif stage == 'internal-workers':
        pair = (binding.source + ' ' + binding.cluster + '\n').encode('ascii')
        if (
            services != {'db', 'redis', 'secret-store', 'workspace'}
            or _read_private(state / 'installed-source', 128) != expected
            or _read_private(state / 'cluster-id', 128) != (binding.cluster + '\n').encode('ascii')
            or _read_private(state / 'native-schema-ready', 128) != pair
            or _read_private(state / 'native-local-recovery-verified', 128) != pair
            or not (state / records.PUBLICATION_VERIFIED).is_file()
        ):
            raise _deny()
    else:
        raise _deny()


def qualify_markers(state, binding, stage, services):
    try:
        _qualify_markers(state, binding, stage, services)
    except Exception:
        raise _deny() from None


def _run(*args):
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False, timeout=30)
    if result.returncode or len(result.stdout) > 16384:
        raise _deny()
    return result.stdout.strip()


def _cid(project, service):
    value = _run('docker', 'ps', '--no-trunc', '-q', '--filter',
                 'label=com.docker.compose.project=' + project, '--filter',
                 'label=com.docker.compose.service=' + service)
    if re.fullmatch(r'[a-f0-9]{64}', value) is None:
        raise _deny()
    return value


def _busy_locks(state):
    # Independent read-only inspector does not inherit the producer's locks.
    for path in (state.parent / 'lifecycle.lock', state / 'lifecycle.lock'):
        _file(path)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            raise _deny()
        finally:
            os.close(fd)


def _current(project, cluster, stage, *, independent=False):
    if os.geteuid() != 1000 or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}',project) is None:
        raise _deny()
    if not independent and os.environ.get('KAORI_PORTABLE_PROJECT') != project:
        raise _deny()
    state = finish._state(project)
    if os.path.lexists(exchange.EXCHANGE / exchange.REFUSED):
        raise _deny()
    (_busy_locks if independent else finish._locks)(state)
    source = _run('git', 'rev-parse', 'HEAD')
    if _run('git', 'status', '--porcelain', '--untracked-files=all'):
        raise _deny()
    operator = 'kaori-portable-operator-' + project.rsplit('-',1)[1]
    cid,image,running = _run('docker','inspect','--type','container','--format','{{.Id}}|{{.Image}}|{{.State.Running}}',operator).split('|')
    if (
        re.fullmatch(r'[a-f0-9]{64}',cid) is None
        or cid[:12] != socket.gethostname()
        or running != 'true'
        or _run('docker','image','inspect','--format','{{index .Config.Labels "org.opencontainers.image.revision"}}',image) != source
    ):
        raise _deny()
    binding = public.Binding(project,cluster,source,image)
    if not public.valid(binding):
        raise _deny()
    raw,nonce,pin,_ = exchange._read_selection(binding)
    row=exchange._mount_row(STAGES)
    info=STAGES.lstat()
    if (
        not row[3].endswith('/kaori-fresh-lifecycle-'+nonce) or 'rw' not in row[5].split(',')
        or 'ro' in row[5].split(',') or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 1000 or stat.S_IMODE(info.st_mode) != 0o700
        or os.statvfs(STAGES).f_flag & os.ST_RDONLY
    ):
        raise _deny()
    running_services=_run('docker','ps','--filter','label=com.docker.compose.project='+project,
                          '--format','{{.Label "com.docker.compose.service"}}').splitlines()
    if len(running_services)!=len(set(running_services)):
        raise _deny()
    qualify_markers(state,binding,stage,set(running_services))
    native=json.loads(_run('docker','exec',_cid(project,'secret-store'),'env',
                           'BAO_ADDR=https://secret-store:8200','BAO_CACERT=/openbao/config/tls/ca.crt',
                           'bao','status','-format=json'))
    if native.get('initialized') is not True or native.get('sealed') is not False or native.get('cluster_id')!=cluster:
        raise _deny()
    if stage=='virgin-schema':
        if _run('docker','exec',_cid(project,'db'),'psql','-X','-w','-U','postgres','-d','kaori',
                '-At','-v','ON_ERROR_STOP=1','-c',
                "SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f','S')") != '0':
            raise _deny()
    if stage=='internal-workers':
        workspace=_cid(project,'workspace')
        workspace_image=_run('docker','inspect','--format','{{.Image}}',workspace)
        records.require_completed_fresh_custody(state,project,cluster,source,workspace_image)
    (_busy_locks if independent else finish._locks)(state)
    return state,binding,nonce,pin,raw,(info.st_dev,info.st_ino)


def _request(current, stage, now):
    _,binding,nonce,_,_,_=current
    with delivery._locked(STAGES) as fd:
        delivery._not_refused(fd,stage)
        raw=delivery._read(fd,stage+'.request.json')
    data=json.loads(raw)
    return decision.read_request(raw,binding=binding,session_nonce=nonce,request_nonce=data['request_nonce'],stage=stage,now=now)


def wait_stage(project,cluster,stage):
    current=_current(project,cluster,stage)
    state,binding,nonce,pin,_,_=current
    now=datetime.now(UTC)
    request_nonce=secrets.token_hex(16)
    raw=decision.request_wire(binding,nonce,request_nonce,stage,now)
    request=decision.read_request(raw,binding=binding,session_nonce=nonce,request_nonce=request_nonce,stage=stage,now=now)
    delivery.issue_request(STAGES,request,now=now)
    deadline=time.monotonic()+decision.WINDOW.total_seconds()
    while time.monotonic()<deadline:
        if _current(project,cluster,stage)!=current or _request(current,stage,datetime.now(UTC))!=request:
            raise _deny()
        if os.path.lexists(STAGES/(stage+'.approval.json')):
            result=delivery.consume_approval(STAGES,state,request,pin,now=datetime.now(UTC))
            if result!=request.fingerprint or _current(project,cluster,stage)!=current:
                raise _deny()
            return
        time.sleep(1)
    raise _deny()


def inspect_stage(project,cluster,stage):
    current=_current(project,cluster,stage,independent=True)
    request=_request(current,stage,datetime.now(UTC))
    if _current(project,cluster,stage,independent=True)!=current:
        raise _deny()
    return request.fingerprint


if __name__=='__main__':
    try:
        if len(sys.argv)==4:
            wait_stage(*sys.argv[1:])
        elif len(sys.argv)==5 and sys.argv[1]=='inspect':
            print(inspect_stage(*sys.argv[2:]))
        else:
            raise _deny()
    except Exception:
        raise SystemExit('ABORT: fresh native stage decision unavailable; preserve target') from None
