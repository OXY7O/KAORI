"""Stock-Python protected pre-retirement launcher.

The portable operator does not import application dependencies. Native
children independently authenticate the receipt and rederive the exact
cohort. Caller is the authenticated installer selection/response path, under
both canonical lifecycle locks. No generic command, App endpoint or root
input outside the existing private bootstrap.
"""

from __future__ import annotations

import fcntl
import os
import re
import secrets
import subprocess
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_custody_records as records
from scripts.devcontainer import fresh_native_custody_retirement as finish

# Read from the existing module rather than an environment/caller override.
from scripts.devcontainer import portable_worker_custody_setup as worker_setup
from scripts.devcontainer.portable_docker import private_subpath
from scripts.devcontainer.portable_worker_custody_setup import _job, _mount, _read_private

STATE = '/run/kaori/fresh-custody-state'
LEASE_TARGET = STATE + '/' + public.LEASE_FILE
LEASE_LABEL = 'org.kaori.fresh-custody-lease'
LEASE_SECONDS = 150
OUTPUT_LIMIT = 4096
APPROVAL_LIMIT = 4096
CA = '/run/kaori/operator-ca.crt'
PHASES = ('create', 'write', 'read', 'provision', 'inspect')
RECEIPTS = ('prepared-source', 'native-schema-ready', records.PREPARATION_CLAIM, 'native-preinit')


def _deny():
    return ValueError('Protected portable fresh native launch refused; preserve target without retry')


def _state(project):
    return finish._state(project)


def lease_wire(value, nonce, issued):
    if (
        type(value) is not public.PublicFreshCohort
        or re.fullmatch(r'[a-f0-9]{32}', nonce) is None
        or type(issued) is not datetime
        or issued.utcoffset() != timedelta(0)
    ):
        raise _deny()
    return public.canonical(
        {
            'schema': 'kaori.native_fresh_custody.live_lease.v1',
            'binding': asdict(value.binding),
            'cohort_fingerprint': value.fingerprint,
            'nonce': nonce,
            'issued_at': issued.isoformat(),
            'expires_at': (issued + timedelta(seconds=LEASE_SECONDS)).isoformat(),
        }
    )


def _child_name(nonce):
    if re.fullmatch(r'[a-f0-9]{32}', nonce) is None:
        raise _deny()
    return 'kaori-fresh-native-custody-' + nonce


def _public_mount(project, relative, target, readonly=True):
    return (
        f'type=volume,source={worker_setup.VOLUME},volume-subpath={private_subpath(project, relative)},'
        f'volume-nocopy,target={target}' + (',readonly' if readonly else '')
    )


def _issuer_volume(binding):
    if not public.valid(binding):
        raise _deny()
    return binding.project + '-issuer-authority'


def job_command(value, *, checkout, phase, lease_nonce=None):
    if (
        type(value) is not public.PublicFreshCohort
        or not public.valid(value.binding)
        or phase not in PHASES
        or (phase == 'provision') != (lease_nonce is not None)
    ):
        raise _deny()
    if public.qualify_cohort(value.binding, value.raw_intakes, value.preparation_time) != value:
        raise _deny()
    binding = value.binding
    project = binding.project
    volume = _issuer_volume(binding)
    args = _job(project, checkout, network=project + '_default' if phase == 'provision' else 'none')
    if phase in ('create', 'write'):
        args[args.index('--user') + 1] = '0:0'
        args.extend(['--cap-add', 'DAC_OVERRIDE'])
    if phase not in ('read', 'inspect'):
        args.append('--interactive')
    mounts = [*(_mount(project, name, STATE + '/' + name) for name in RECEIPTS)]
    for group, relative in zip(('worker', 'runtime', 'technical'), records.GROUPS, strict=True):
        mounts.append(
            _public_mount(
                project, relative + '/intake.json', '/run/kaori/fresh-custody-input/' + group + '/intake.json'
            )
        )
    mounts.append(
        f'type=volume,source={volume},volume-subpath=root.pub,volume-nocopy,target=/run/kaori/fresh-custody-owner.pub,readonly'
    )
    parent = 'combined-independent-witness/fresh-custody-approval'
    generation = parent + '/' + value.fingerprint
    if phase == 'create':
        mounts.append(_public_mount(project, parent, '/run/kaori/fresh-custody-approval-parent', False))
    elif phase == 'write':
        mounts.append(_public_mount(project, generation, '/run/kaori/fresh-custody-approval-writer', False))
    elif phase != 'inspect':
        mounts.append(_public_mount(project, generation, '/run/kaori/fresh-custody-approval'))
    if phase == 'provision':
        mounts.extend(
            [
                _public_mount(project, records.PROVISION_CLAIM, '/run/kaori/fresh-custody-claim.json'),
                _mount(project, 'public-ca.crt', CA),
                _mount(project, public.LEASE_FILE, LEASE_TARGET),
            ]
        )
        args.extend(
            [
                '--name',
                _child_name(lease_nonce),
                '--label',
                LEASE_LABEL + '=' + lease_nonce,
                '-e',
                'APP_ENV=development',
                '-e',
                'KAORI_LOCAL_RECOVERY_TARGET=' + project,
                '-e',
                'KAORI_LOCAL_FRESH_CUSTODY_PROVISION=1',
                '-e',
                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                '-e',
                'INTEGRATION_OPENBAO_CA_BUNDLE=' + CA,
            ]
        )
    for mount in mounts:
        args.extend(['--mount', mount])
    return [
        *args,
        binding.image,
        '-B',
        '-m',
        'scripts.devcontainer.fresh_native_custody_job',
        phase,
        project,
        binding.cluster,
        binding.source,
        binding.image,
        *([lease_nonce] if lease_nonce is not None else []),
    ]


def _docker_owned_child(name, nonce):
    def capture(args):
        result = subprocess.run(['docker', *args], capture_output=True, check=False, timeout=15)
        if result.returncode or len(result.stdout) > 1024:
            raise _deny()
        return result.stdout.decode('ascii').strip()

    lookup = ['ps', '-a', '--no-trunc', '--filter', 'name=^/' + name + '$', '--format', '{{.ID}}']
    rows = capture(lookup).splitlines()
    if not rows:
        return None
    if len(rows) != 1 or re.fullmatch(r'[a-f0-9]{64}', rows[0]) is None:
        raise _deny()
    cid = rows[0]
    inspected = subprocess.run(
        ['docker', 'inspect', '--type', 'container', '--format',
         '{{.Id}}|{{.Name}}|{{index .Config.Labels "' + LEASE_LABEL + '"}}|{{.State.Running}}', cid],
        capture_output=True, check=False, timeout=15,
    )
    if inspected.returncode:
        # An auto-removed child can disappear between listing and inspect.
        # Never trust the inspect error itself: independently confirm exact
        # name absence. Any present/replaced identity or lookup error refuses.
        if not capture(lookup).splitlines():
            return None
        raise _deny()
    if len(inspected.stdout) > 1024:
        raise _deny()
    found = inspected.stdout.decode('ascii').strip()
    fields = found.split('|')
    if len(fields) != 4 or fields[:3] != [cid, '/' + name, nonce] or fields[3] not in ('true', 'false'):
        raise _deny()
    return cid, fields[3] == 'true'


def _ensure_child_ceased(name, nonce):
    child = _docker_owned_child(name, nonce)
    if child is None or not child[1]:
        return False
    subprocess.run(
        ['docker', 'stop', '--time', '5', child[0]],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=20,
    )
    after = _docker_owned_child(name, nonce)
    if after is not None and (after[0] != child[0] or after[1]):
        raise _deny()
    return True


def _current(value):
    binding, checkout = finish.current_binding(value.binding.project, value.binding.cluster, retired=False)
    state = _state(binding.project)
    if (
        binding != value.binding
        or _read_private(state / records.PREPARATION_CLAIM, 4096) != records.preparation_record(asdict(binding))
        or tuple(_read_private(state / relative / 'intake.json', 16384) for relative in records.GROUPS)
        != value.raw_intakes
        or public.qualify_cohort(binding, value.raw_intakes, datetime.now(UTC)).fingerprint != value.fingerprint
    ):
        raise _deny()
    return checkout


def _invoke(value, checkout, phase, data):
    fd = None
    nonce = None
    stopped = False
    try:
        if phase == 'provision':
            nonce = secrets.token_hex(16)
            lease = _state(value.binding.project) / public.LEASE_FILE
            wire = lease_wire(value, nonce, datetime.now(UTC))
            finish._create_once(lease, wire)
            fd = os.open(lease, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.read(fd, 4097) != wire:
                raise _deny()
        try:
            result = subprocess.run(
                ['docker', *job_command(value, checkout=checkout, phase=phase, lease_nonce=nonce)],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=120 if phase == 'provision' else 30,
            )
        finally:
            if nonce is not None:
                stopped = _ensure_child_ceased(_child_name(nonce), nonce)
        if stopped or result.returncode or not 0 < len(result.stdout) <= OUTPUT_LIMIT:
            raise _deny()
        return result.stdout
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def reserve(value, readback):
    checkout = _current(value)
    state = _state(value.binding.project)

    def check():
        if _current(value) != checkout or readback() != value.fingerprint:
            raise _deny()

    check()
    path = state / records.PROVISION_CLAIM
    if os.path.lexists(path):
        raise _deny()
    raw = records.provision_claim(asdict(value.binding), value.fingerprint)
    finish._create_once(path, raw)
    check()
    if _read_private(path, 4096) != raw:
        raise _deny()


def launch_and_store(value, signed_receipt, bootstrap_root):
    """Existing locked operator, independently owner-approved exact receipt only."""
    try:
        if (
            type(value) is not public.PublicFreshCohort
            or type(signed_receipt) is not bytes
            or not 0 < len(signed_receipt) <= APPROVAL_LIMIT
            or type(bootstrap_root) is not str
            or not 1 <= len(bootstrap_root) <= 4096
            or not all(33 <= ord(c) <= 126 for c in bootstrap_root)
        ):
            raise _deny()
        private = (bootstrap_root + chr(10)).encode('ascii')
        checkout = _current(value)
        expected = (value.fingerprint + chr(10)).encode('ascii')

        def invoke(phase, data):
            if _current(value) != checkout:
                raise _deny()
            raw = _invoke(value, checkout, phase, data)
            if _current(value) != checkout:
                raise _deny()
            return raw

        for phase in ('create', 'write'):
            if invoke(phase, signed_receipt) != expected:
                raise _deny()

        def readback():
            if invoke('read', b'') != expected:
                raise _deny()
            return value.fingerprint

        reserve(value, readback)
        native_wire = invoke('provision', private)
        result = public.read_pending_record(value.binding, value.raw_intakes, public.pending_record(value, native_wire))
        finish.store_native_pending(value.binding, value.raw_intakes, value.preparation_time, native_wire)
        return result
    except Exception:
        raise _deny() from None
