"""Protected native fresh custody port adapter: fixed public intakes and owner receipt.

No user-supplied file selector, new signer or generic digest approval. The
existing initial installer supplies the independently pinned owner key,
exact fresh native binding and transient bootstrap authority privately.
There is no App route or automatically registered installer command here.
"""

from __future__ import annotations

import json
import os
import posixpath
import stat
from dataclasses import asdict, replace
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.security.authority_files import read_authority_file
from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_records as records
from scripts.devcontainer.combined_native_witness_producer import _envelope, _valid_signature
from scripts.devcontainer.portable_docker import VOLUME, private_subpath
from scripts.devcontainer.portable_worker_custody_setup import RELATIVE, RUNTIME_RELATIVE, TECHNICAL_RELATIVE

BASE = Path('/run/kaori/fresh-custody-input')
APPROVAL = Path('/run/kaori/fresh-custody-approval')
CLAIM_TARGET = Path('/run/kaori/fresh-custody-claim.json')
APPROVAL_FILE = 'approval.json'
SCHEMA = 'kaori.native_fresh_custody.cohort_approval.v1'
GROUPS = (('worker', RELATIVE), ('runtime', RUNTIME_RELATIVE), ('technical', TECHNICAL_RELATIVE))
INTAKE_LIMIT = 16384
APPROVAL_LIMIT = 4096


def _deny():
    return ValueError('Protected fresh native custody owner input unqualified; preserve target')


def _intake_target(binding, index):
    if not cohort._binding_valid(binding) or type(index) is not int or not 0 <= index < len(GROUPS):
        raise _deny()
    name, relative = GROUPS[index]
    return BASE / name / 'intake.json', private_subpath(binding.project, relative + '/intake.json')


def fresh_intake_mounts(binding):
    """Only public intake files, never workload identities or writable input."""
    return tuple(
        f'type=volume,source={VOLUME},volume-subpath={subpath},volume-nocopy,target={target},readonly'
        for target, subpath in (_intake_target(binding, index) for index in range(len(GROUPS)))
    )


def _approval_subpath(value):
    if type(value) is not cohort.FreshCustodyCohort or not _digest(value.fingerprint):
        raise _deny()
    return private_subpath(
        value.binding.project, 'combined-independent-witness/fresh-custody-approval/' + value.fingerprint
    )


def fresh_approval_mount(value):
    return f'type=volume,source={VOLUME},volume-subpath={_approval_subpath(value)},volume-nocopy,target={APPROVAL},readonly'


def _require_mount(target, subpath, *, file):
    suffix = '/volumes/' + VOLUME + '/_data/' + subpath
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and (row[4] == str(target) or row[4].startswith(str(target) + '/'))
    ]
    info = target.lstat()
    if (
        len(rows) != 1
        or rows[0][4] != str(target)
        or not rows[0][3].endswith(suffix)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or 'ro' not in rows[0][5].split(',')
        or 'rw' in rows[0][5].split(',')
        or target.resolve(strict=True) != target
        or not (stat.S_ISREG(info.st_mode) if file else stat.S_ISDIR(info.st_mode))
        or info.st_uid != (1000 if file else 0)
        or (stat.S_IMODE(info.st_mode) != 0o600 if file else info.st_mode & 0o022)
        or not os.statvfs(target).f_flag & os.ST_RDONLY
    ):
        raise _deny()
    return info


def _read_protected_file(target, subpath, limit):
    initial = _require_mount(target, subpath, file=True)
    fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            (info.st_dev, info.st_ino) != (initial.st_dev, initial.st_ino)
            or info.st_uid != 1000
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or not 0 < info.st_size <= limit
            or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        raw = stream.read(limit + 1)
        if len(raw) != info.st_size:
            raise _deny()
    after = _require_mount(target, subpath, file=True)
    if (initial.st_dev, initial.st_ino, initial.st_size, initial.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise _deny()
    return raw


def _read_protected_intake(binding, index):
    return _read_protected_file(*_intake_target(binding, index), INTAKE_LIMIT)


def fresh_provision_claim_mount(value):
    if type(value) is not cohort.FreshCustodyCohort or not _digest(value.fingerprint):
        raise _deny()
    subpath = private_subpath(value.binding.project, records.PROVISION_CLAIM)
    return f'type=volume,source={VOLUME},volume-subpath={subpath},volume-nocopy,target={CLAIM_TARGET},readonly'


def _read_provision_claim(value):
    return _read_protected_file(CLAIM_TARGET, private_subpath(value.binding.project, records.PROVISION_CLAIM), 4096)


def _require_approval_mount(value):
    _require_mount(APPROVAL, _approval_subpath(value), file=False)
    return APPROVAL


def _qualify_approval(wire, value, key, now):
    payload, sig = _envelope(wire, APPROVAL_LIMIT)
    if (
        set(payload)
        != {
            'schema',
            'binding',
            'cohort_fingerprint',
            'decision',
            'operation',
            'issued_at',
            'expires_at',
            'execution_authorized',
            'mutation_authorized',
            'provider_registration_authorized',
        }
        or payload['schema'] != SCHEMA
        or canonical_statement({'binding': payload['binding']})
        != canonical_statement({'binding': asdict(value.binding)})
        or payload['cohort_fingerprint'] != value.fingerprint
        or payload['decision'] != 'approve'
        or payload['operation'] != 'prepare_fresh_custody_cohort'
        or any(
            payload[field] is not False
            for field in ('execution_authorized', 'mutation_authorized', 'provider_registration_authorized')
        )
    ):
        raise _deny()
    issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
    if not max(_timestamp(json.loads(raw)['issued_at']) for raw in value.raw_intakes) <= issued <= now < expires <= min(
        row.expires_at for row in value.intakes
    ) or not _valid_signature(payload, sig, key, now):
        raise _deny()


def provision_fresh_managed_custody_from_owner(*, binding, transport, root, read_binding, read_owner_key, clock):
    """Connect fixed mounted public intake, independently pinned approval and existing native root.

    The owner pin and exact virgin-install binding must be supplied by the
    admitted native bootstrap, not inferred from the receipt. The only
    privileged operation is the existing canonical native provisioning job.
    """
    try:
        if not all(callable(port) for port in (read_binding, read_owner_key, clock)):
            raise _deny()

        def read_intakes():
            if read_binding() != binding:
                raise _deny()
            result = tuple(_read_protected_intake(binding, i) for i in range(3))
            if read_binding() != binding:
                raise _deny()
            return result

        ports = cohort.FreshCustodyReadPorts(read_binding, read_intakes, clock, lambda: None)
        value = cohort.prepare_fresh_custody_cohort(binding=binding, ports=ports)

        def read_approval():
            key = read_owner_key()
            if (
                type(key) is not bytes
                or len(key) != 32
                or read_binding() != binding
                or _read_provision_claim(value) != records.provision_claim(asdict(binding), value.fingerprint)
            ):
                raise _deny()
            folder = _require_approval_mount(value)
            if os.listdir(folder) != [APPROVAL_FILE]:
                raise _deny()
            wire = read_authority_file(folder, APPROVAL_FILE, max_bytes=APPROVAL_LIMIT)
            _qualify_approval(wire, value, key, clock())
            _require_approval_mount(value)
            if (
                os.listdir(folder) != [APPROVAL_FILE]
                or read_authority_file(folder, APPROVAL_FILE, max_bytes=APPROVAL_LIMIT) != wire
                or read_owner_key() != key
                or read_binding() != binding
                or _read_provision_claim(value) != records.provision_claim(asdict(binding), value.fingerprint)
            ):
                raise _deny()
            _qualify_approval(wire, value, key, clock())
            _require_approval_mount(value)
            return value.fingerprint

        return cohort.provision_fresh_custody_cohort(
            value, transport=transport, root=root, ports=replace(ports, read_approval=read_approval)
        )
    except Exception:
        raise _deny() from None
