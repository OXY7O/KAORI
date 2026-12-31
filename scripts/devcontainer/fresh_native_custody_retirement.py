"""Portable operator's dependency-free protected fresh custody finalizer.

Called under both existing lifecycle locks before and after canonical root
retirement/registration/recovery. Native purpose readback runs in separate
narrow installed-image children; this operator never reads a private key or
root credential. No user command, App route, recovery or execution grant.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import subprocess
import sys
from dataclasses import asdict
from datetime import datetime, timedelta

from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_custody_records as records
from scripts.devcontainer.portable_docker import PARENT, PROJECT, source_path
from scripts.devcontainer.portable_worker_custody_setup import _docker, _git, _job, _mount, _read_private
from scripts.devcontainer.technical_custody_public import purposes

STATE = '/run/kaori/fresh-custody-state'
CA = '/run/kaori/operator-ca.crt'
MARKER = 'native-local-recovery-verified'
PIN_DIR = '/run/kaori/worker-authority-custody'
LEASE_LABEL = 'org.kaori.fresh-custody-lease'
RECEIPTS = (
    'prepared-source',
    'native-schema-ready',
    'native-preinit',
    records.PREPARATION_CLAIM,
    records.PROVISION_CLAIM,
    public.PENDING_FILE,
    MARKER,
)


def _deny():
    return ValueError('Protected fresh native retirement handoff incomplete; preserve target')


def _state(project):
    if PROJECT.fullmatch(project) is None:
        raise _deny()
    path = PARENT / project
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 1000
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise _deny()
    return path


def _locks(state):
    for fd, path in ((8, PARENT / 'lifecycle.lock'), (9, state / 'lifecycle.lock')):
        info, actual = os.fstat(fd), path.lstat()
        if (
            os.readlink(f'/proc/self/fd/{fd}') != str(path)
            or path.resolve(strict=True) != path
            or not stat.S_ISREG(info.st_mode)
            or (info.st_dev, info.st_ino) != (actual.st_dev, actual.st_ino)
        ):
            raise _deny()
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def current_binding(project, cluster, *, retired):
    if os.geteuid() != 1000 or os.getenv('KAORI_PORTABLE_PROJECT') != project:
        raise _deny()
    state = _state(project)
    _locks(state)
    if any(os.path.lexists(state / name) for name in ('installed-source', 'cluster-id')):
        raise _deny()
    marker = state / MARKER
    info = (state / 'native-preinit').lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 1000
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_size != 0
    ):
        raise _deny()
    source = _git('rev-parse', 'HEAD')
    expected = (source + ' ' + cluster + chr(10)).encode('ascii')
    if (
        _git('status', '--porcelain', '--untracked-files=all')
        or _read_private(state / 'prepared-source', 128) != (source + chr(10)).encode('ascii')
        or _read_private(state / 'native-schema-ready', 128) != expected
        or (retired and _read_private(marker, 128) != expected)
        or (not retired and os.path.lexists(marker))
    ):
        raise _deny()
    cid = _docker(
        'ps',
        '--no-trunc',
        '-q',
        '--filter',
        'label=com.docker.compose.project=' + project,
        '--filter',
        'label=com.docker.compose.service=workspace',
    )
    if re.fullmatch(r'[a-f0-9]{64}', cid) is None:
        raise _deny()
    image = _docker('inspect', '--type', 'container', '--format', '{{.Image}}', cid)
    binding = public.Binding(project, cluster, source, image)
    if (
        not public.valid(binding)
        or _docker(
            'network', 'inspect', '--format', '{{index .Labels "com.docker.compose.project"}}', project + '_default'
        )
        != project
    ):
        raise _deny()
    checkout = os.environ['KAORI_PORTABLE_SOURCE']
    source_path(checkout, 'app')
    source_path(checkout, 'scripts')
    _locks(state)
    return binding, checkout


def _read_intakes(state):
    return tuple(_read_private(state / relative / 'intake.json', 16384) for relative in records.GROUPS)


def _verify_inactive_lease(state, value, *, check_daemon):
    path = state / public.LEASE_FILE
    raw = _read_private(path, 4096)
    data = json.loads(raw)
    if (
        type(data) is not dict
        or public.canonical(data) != raw
        or set(data) != {'schema', 'binding', 'cohort_fingerprint', 'nonce', 'issued_at', 'expires_at'}
        or data['schema'] != 'kaori.native_fresh_custody.live_lease.v1'
        or data['binding'] != asdict(value.binding)
        or data['cohort_fingerprint'] != value.fingerprint
        or re.fullmatch(r'[a-f0-9]{32}', data['nonce']) is None
    ):
        raise _deny()
    issued, expires = (datetime.fromisoformat(data[k]) for k in ('issued_at', 'expires_at'))
    if (
        issued.utcoffset() != timedelta(0)
        or expires.utcoffset() != timedelta(0)
        or expires - issued != timedelta(seconds=150)
    ):
        raise _deny()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 1000
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or stream.read(4097) != raw
        ):
            raise _deny()
        fcntl.flock(stream.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        if check_daemon:
            name = 'kaori-fresh-native-custody-' + data['nonce']
            ids = _docker(
                'ps', '-a', '--no-trunc', '--filter', 'name=^/' + name + '$', '--format', '{{.ID}}'
            ).splitlines()
            if ids:
                if len(ids) != 1 or re.fullmatch(r'[a-f0-9]{64}', ids[0]) is None:
                    raise _deny()
                observed = _docker(
                    'inspect',
                    '--type',
                    'container',
                    '--format',
                    '{{.Id}}|{{.Name}}|{{index .Config.Labels "' + LEASE_LABEL + '"}}|{{.State.Running}}',
                    ids[0],
                )
                if observed != '|'.join((ids[0], '/' + name, data['nonce'], 'false')):
                    raise _deny()
        if _read_private(path, 4096) != raw:
            raise _deny()
    return raw


def _create_once(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


def _qualify_claims(state, value):
    if (
        _read_private(state / records.PREPARATION_CLAIM, 4096) != records.preparation_record(asdict(value.binding))
        or _read_private(state / records.PROVISION_CLAIM, 4096)
        != records.provision_claim(asdict(value.binding), value.fingerprint)
        or _read_intakes(state) != value.raw_intakes
    ):
        raise _deny()


def store_native_pending(binding, raw_intakes, preparation_time, native_wire):
    """Protected launcher stores only the successful, ceased native child result.

    No CLI accepts arbitrary pending data; caller is the admitted installer
    holding lifecycle locks after a verified launch. The canonical pending
    guard separately refuses any missing or uncertain child state.
    """
    value = public.qualify_cohort(binding, raw_intakes, preparation_time)
    raw = public.pending_record(value, native_wire)
    observed, checkout = current_binding(binding.project, binding.cluster, retired=False)
    state = _state(binding.project)
    if observed != binding:
        raise _deny()
    _qualify_claims(state, value)
    _verify_inactive_lease(state, value, check_daemon=True)
    if current_binding(binding.project, binding.cluster, retired=False) != (binding, checkout):
        raise _deny()
    _create_once(state / public.PENDING_FILE, raw)
    if _read_private(state / public.PENDING_FILE, public.LIMIT) != raw:
        raise _deny()


def read_pending_state(project, cluster, *, retired, check_daemon=True):
    binding, checkout = current_binding(project, cluster, retired=retired)
    state = _state(project)
    native_record = _read_private(state / public.PENDING_FILE, public.LIMIT)
    record = public.read_pending_record(binding, _read_intakes(state), native_record)
    _qualify_claims(state, record.cohort)
    _verify_inactive_lease(state, record.cohort, check_daemon=check_daemon)
    if (
        current_binding(project, cluster, retired=retired) != (binding, checkout)
        or _read_private(state / public.PENDING_FILE, public.LIMIT) != native_record
    ):
        raise _deny()
    return record, checkout


def pin_command(record, purpose, *, checkout):
    value = record.cohort
    binding = value.binding
    groups = [i for i, (runtime, technical) in enumerate(public.GROUP_FLAGS) if purpose in purposes(runtime, technical)]
    if len(groups) != 1 or not public.valid(binding):
        raise _deny()
    relative = records.GROUPS[groups[0]]
    args = _job(binding.project, checkout, network=binding.project + '_default')
    mounts = [*(_mount(binding.project, name, STATE + '/' + name) for name in RECEIPTS)]
    for group, name in zip(('worker', 'runtime', 'technical'), records.GROUPS, strict=True):
        mounts.append(
            _mount(binding.project, name + '/intake.json', '/run/kaori/fresh-custody-input/' + group + '/intake.json')
        )
    mounts.extend(
        [
            _mount(binding.project, relative + '/identities/' + purpose + '.pem', PIN_DIR + '/' + purpose + '.pem'),
            _mount(binding.project, 'public-ca.crt', CA),
        ]
    )
    for mount in mounts:
        args.extend(['--mount', mount])
    args.extend(
        [
            '-e',
            'APP_ENV=development',
            '-e',
            'KAORI_LOCAL_RECOVERY_TARGET=' + binding.project,
            '-e',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
            '-e',
            'INTEGRATION_OPENBAO_CA_BUNDLE=' + CA,
        ]
    )
    return [
        *args,
        binding.image,
        '-B',
        '-m',
        'scripts.devcontainer.fresh_native_custody_pin_job',
        binding.project,
        binding.cluster,
        binding.source,
        binding.image,
        purpose,
    ]


def _read_pin(record, purpose, checkout):
    result = subprocess.run(
        ['docker', *pin_command(record, purpose, checkout=checkout)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=30,
    )
    if result.returncode or re.fullmatch(rb'[a-f0-9]{64}\n', result.stdout) is None:
        raise _deny()
    return result.stdout[:-1].decode('ascii')


def finalize(project, cluster):
    record, checkout = read_pending_state(project, cluster, retired=True)
    value = record.cohort
    state = _state(project)

    def current():
        if read_pending_state(project, cluster, retired=True, check_daemon=False) != (record, checkout):
            raise _deny()

    def verify_pins():
        for group in record.pins:
            for purpose, pin in group:
                current()
                if _read_pin(record, purpose, checkout) != pin:
                    raise _deny()
                current()

    current()
    if any(os.path.lexists(state / name) for name in (records.PUBLICATION_PENDING, records.PUBLICATION_VERIFIED)):
        raise _deny()
    for relative in records.GROUPS:
        folder = state / relative / 'output'
        info = folder.lstat()
        if (
            folder.resolve(strict=True) != folder
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 1000
            or stat.S_IMODE(info.st_mode) != 0o700
            or list(folder.iterdir())
        ):
            raise _deny()
    outputs = public.handoffs(record)
    raw = records.publication_record(asdict(value.binding), value.fingerprint, value.raw_intakes, outputs)
    verify_pins()
    _create_once(state / records.PUBLICATION_PENDING, raw)
    for relative, wire in zip(records.GROUPS, outputs, strict=True):
        current()
        _create_once(state / relative / 'output' / 'public-pins.json', wire)
    verify_pins()
    if (
        tuple(_read_private(state / relative / 'output' / 'public-pins.json', 16384) for relative in records.GROUPS)
        != outputs
    ):
        raise _deny()
    current()
    _create_once(state / records.PUBLICATION_VERIFIED, raw)
    records.require_completed_fresh_custody(state, project, cluster, value.binding.source, value.binding.image)


def main():
    try:
        if len(sys.argv) != 4 or sys.argv[1] not in ('verify-pending', 'finalize'):
            raise _deny()
        phase, project, cluster = sys.argv[1:]
        if phase == 'verify-pending':
            read_pending_state(project, cluster, retired=False)
            print('FRESH_CUSTODY_PENDING_VERIFIED=PASS; qualified native pending result, no execution authority')
        else:
            finalize(project, cluster)
            print('FRESH_CUSTODY_FINAL_PUBLICATION=PASS; independently verified native pins only')
    except Exception:
        raise SystemExit('ABORT: fresh native custody retirement unqualified; preserve target') from None


if __name__ == '__main__':
    main()
