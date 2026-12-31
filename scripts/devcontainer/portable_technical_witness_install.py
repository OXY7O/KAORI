"""Standard-library host supervisor for six exact read-only native checks.

The public provision receipt remains historical and immutable across source
upgrades. Verify the existing enrollment rather than repeat recovery. No
installation manifest, observer appointment, provider source or mount is
published here: those require a separately admitted independent owner.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

from scripts.devcontainer.portable_docker import PARENT, ROOT
from scripts.devcontainer.portable_worker_custody_setup import (
    RELATIVE,
    RUNTIME_RELATIVE,
    TECHNICAL_RELATIVE,
    _binding,
    _git,
    _job,
    _mount,
    _read_private,
    require,
)
from scripts.devcontainer.technical_custody_public import TECHNICAL_PURPOSES, qualify_public_handoff

BASE = '/run/kaori/technical-witness-input'


@dataclass(frozen=True, slots=True, repr=False)
class PriorCustody:
    workloads: tuple[str, ...]
    roots: tuple[str, ...]


@dataclass(frozen=True, slots=True, repr=False)
class CompletedTechnicalCustody:
    origin: str
    intake: bytes
    proof: bytes
    prior: PriorCustody
    pins: tuple[tuple[str, str, str], ...]


def _pair(project, cluster, source, image, state, relative, *, runtime=False, technical=False):
    folder = state / relative
    for directory in (folder, folder / 'output'):
        info = directory.lstat()
        require(
            directory.resolve(strict=True) == directory
            and stat.S_ISDIR(info.st_mode)
            and info.st_uid == 1000
            and stat.S_IMODE(info.st_mode) == 0o700,
            'Protected custody record directory not qualified',
        )
    raw = _read_private(folder / 'intake.json', 16384)
    proof = _read_private(folder / 'output/public-pins.json', 16384)
    origin = json.loads(raw)['source']
    _binding(project, cluster, origin, image)
    # Only exact older, already admitted source on current ancestry is reusable.
    subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', origin, source], check=True, timeout=15)
    record = qualify_public_handoff(
        raw, proof, project=project, cluster=cluster, source=origin, image=image, runtime=runtime, technical=technical
    )
    return record, raw, proof


def prior_custody(project, cluster, source, image, state):
    from scripts.devcontainer.fresh_native_custody_records import require_completed_fresh_custody

    require_completed_fresh_custody(state, project, cluster, source, image)
    old, _, _ = _pair(project, cluster, source, image, state, RELATIVE)
    runtime, _, _ = _pair(project, cluster, source, image, state, RUNTIME_RELATIVE, runtime=True)
    workloads = old.workloads + runtime.workloads
    roots = old.roots + runtime.roots
    require(len(set(workloads)) == len(set(roots)) == 4, 'Distinct prior native custody required')
    return PriorCustody(workloads, roots)


def technical_readback_command(*, project, cluster, source, image, checkout, purpose, public_pin=False, session=False):
    _binding(project, cluster, source, image)
    require(
        purpose in TECHNICAL_PURPOSES
        and type(public_pin) is bool
        and type(session) is bool
        and not (public_pin and session),
        'Exact technical purpose required',
    )
    args = _job(project, checkout, network=project + '_default')
    if session:
        args.append('--interactive')
    args += [
        '--mount',
        _mount(project, TECHNICAL_RELATIVE + '/intake.json', BASE + '/intake.json'),
        '--mount',
        _mount(project, TECHNICAL_RELATIVE + '/output/public-pins.json', BASE + '/public-pins.json'),
        '--mount',
        _mount(project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
        '--mount',
        _mount(
            project,
            TECHNICAL_RELATIVE + '/identities/' + purpose + '.pem',
            '/run/kaori/worker-authority-custody/' + purpose + '.pem',
        ),
        '-e',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
        '-e',
        'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
    ]
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.devcontainer.technical_witness_authority_install',
        purpose,
        project,
        cluster,
        source,
        image,
        *(['--public-pin-session'] if session else ['--public-pin'] if public_pin else []),
    ]


def read_completed_technical(project, cluster, source, image, checkout, state):
    require(
        _git('rev-parse', 'HEAD') == source and not _git('status', '--porcelain', '--untracked-files=all'),
        'Exact current source required',
    )
    prior = prior_custody(project, cluster, source, image, state)
    record, raw, proof = _pair(project, cluster, source, image, state, TECHNICAL_RELATIVE, technical=True)
    require(
        not set(record.workloads) & set(prior.workloads) and not set(record.roots) & set(prior.roots),
        'Technical custody must remain distinct from existing roles',
    )
    expected = 'TECHNICAL_CUSTODY_NATIVE_READBACK=' + hashlib.sha256(proof).hexdigest()

    def current():
        require(
            _git('rev-parse', 'HEAD') == source
            and not _git('status', '--porcelain', '--untracked-files=all')
            and _pair(project, cluster, source, image, state, TECHNICAL_RELATIVE, technical=True)
            == (record, raw, proof)
            and prior_custody(project, cluster, source, image, state) == prior,
            'Technical custody or source changed',
        )

    pins = []
    roots = dict(zip(TECHNICAL_PURPOSES, record.roots, strict=True))
    for purpose in TECHNICAL_PURPOSES:
        current()
        args = technical_readback_command(
            project=project,
            cluster=cluster,
            source=record.source,
            image=image,
            checkout=checkout,
            purpose=purpose,
            public_pin=True,
        )
        result = subprocess.run(['docker', *args], capture_output=True, timeout=30, check=False)
        lines = result.stdout.decode('ascii').splitlines()
        match = (
            re.fullmatch(r'TECHNICAL_CUSTODY_NATIVE_PIN=([a-f0-9]{64}):([a-f0-9]{64})', lines[1])
            if len(lines) == 2
            else None
        )
        require(
            result.returncode == 0
            and len(lines) == 2
            and lines[0] == expected
            and match is not None
            and match.group(1) == roots[purpose],
            'Native technical readback refused; preserve target',
        )
        pins.append((purpose, match.group(1), match.group(2)))
    require(len({ref for _, _, ref in pins}) == len(TECHNICAL_PURPOSES), 'Distinct purpose references required')
    current()
    return CompletedTechnicalCustody(record.source, raw, proof, prior, tuple(pins))


def verify_completed_technical(project, cluster, source, image, checkout, state):
    read_completed_technical(project, cluster, source, image, checkout, state)
    print(
        'TECHNICAL_WITNESS_CUSTODY_READBACK=PASS; six exact purpose roles; no observer, provider registration or execution.',
        flush=True,
    )


@dataclass(frozen=True, slots=True, repr=False)
class TechnicalCustodyPreflight:
    """Installer-only readiness, never enrollment, registration or execution authority."""

    state: str
    prior: PriorCustody
    completed: CompletedTechnicalCustody | None
    execution_authorized: bool = False
    enrollment_authorized: bool = False
    provider_registration_authorized: bool = False


def read_technical_custody_preflight(project, cluster, source, image, checkout, state):
    """Classify absence separately from a partial or changed custody record.

    A protected installer can show a setup requirement without entering the
    recovery path. Existing records are always independently qualified; an
    unreadable or partial record refuses rather than authorizing a fresh setup.
    """
    _binding(project, cluster, source, image)
    require(
        type(state) is type(Path()) and state == PARENT / project,
        'Exact protected custody state required',
    )

    def current():
        info = state.lstat()
        require(
            state.resolve(strict=True) == state
            and stat.S_ISDIR(info.st_mode)
            and info.st_uid == 1000
            and stat.S_IMODE(info.st_mode) == 0o700
            and _git('rev-parse', 'HEAD') == source
            and not _git('status', '--porcelain', '--untracked-files=all'),
            'Exact current custody state required',
        )

    current()
    prior = prior_custody(project, cluster, source, image, state)
    folder = state / TECHNICAL_RELATIVE

    def existing():
        try:
            return folder.lstat()
        except FileNotFoundError:
            return None

    def identity(info):
        # Native readback may legitimately update atime; content, ownership
        # and directory identity must remain exact across protected reads.
        if info is None:
            return None
        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    initial = existing()
    if initial is None:
        disposition = TechnicalCustodyPreflight('custody_required', prior, None)
        require(existing() is None, 'Technical custody changed; preserve target')
    else:
        require(
            folder.resolve(strict=True) == folder and stat.S_ISDIR(initial.st_mode),
            'Technical custody record incomplete; preserve target',
        )
        completed = read_completed_technical(project, cluster, source, image, checkout, state)
        require(
            type(completed) is CompletedTechnicalCustody
            and completed.prior == prior
            and len(completed.pins) == len(TECHNICAL_PURPOSES),
            'Technical custody record unqualified; preserve target',
        )
        disposition = TechnicalCustodyPreflight('qualified', prior, completed)
    current()
    require(
        prior_custody(project, cluster, source, image, state) == prior and identity(existing()) == identity(initial),
        'Technical custody or source changed; preserve target',
    )
    return disposition


def _require_preflight_state(project, cluster, source, image, state):
    _binding(project, cluster, source, image)
    require(type(state) is type(Path()) and state == PARENT / project, 'Exact protected custody state required')
    info = state.lstat()
    require(
        state.resolve(strict=True) == state
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == 1000
        and stat.S_IMODE(info.st_mode) == 0o700
        and _git('rev-parse', 'HEAD') == source
        and not _git('status', '--porcelain', '--untracked-files=all'),
        'Exact current custody state required',
    )


def recheck_qualified_technical_custody(project, cluster, source, image, checkout, state, baseline):
    """Recheck public custody and scope within one already qualified installer phase.

    This deliberately does NOT establish current native pins by itself. The
    protected package composer separately reads each exact native pin at every
    currentness boundary. A new phase must first run the full six-purpose
    readback; do not start from a serialized/caller-supplied baseline.
    """
    from scripts.devcontainer.portable_docker import source_path

    source_path(checkout, 'app')
    source_path(checkout, 'scripts')
    _require_preflight_state(project, cluster, source, image, state)
    require(type(baseline) is TechnicalCustodyPreflight, 'Qualified custody baseline required')
    require(
        baseline.execution_authorized is False
        and baseline.enrollment_authorized is False
        and baseline.provider_registration_authorized is False,
        'Custody baseline is not authority',
    )
    prior = prior_custody(project, cluster, source, image, state)
    require(prior == baseline.prior, 'Prior custody changed; preserve target')
    folder = state / TECHNICAL_RELATIVE

    def folder_identity():
        try:
            info = folder.lstat()
        except FileNotFoundError:
            return None
        require(
            folder.resolve(strict=True) == folder and stat.S_ISDIR(info.st_mode),
            'Technical custody record incomplete; preserve target',
        )
        return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_mtime_ns, info.st_ctime_ns)

    first = folder_identity()
    if baseline.state == 'custody_required':
        require(first is None and baseline.completed is None, 'Technical custody changed; preserve target')
    elif baseline.state == 'qualified':
        completed = baseline.completed
        require(
            first is not None and type(completed) is CompletedTechnicalCustody and completed.prior == prior,
            'Technical custody record unqualified; preserve target',
        )
        record, raw, proof = _pair(project, cluster, source, image, state, TECHNICAL_RELATIVE, technical=True)
        expected_roots = dict(zip(TECHNICAL_PURPOSES, record.roots, strict=True))
        rows = completed.pins
        require(
            record.source == completed.origin
            and raw == completed.intake
            and proof == completed.proof
            and not set(record.workloads) & set(prior.workloads)
            and not set(record.roots) & set(prior.roots)
            and len(rows) == len(expected_roots)
            and all(type(row) is tuple and len(row) == 3 for row in rows)
            and {p: key for p, key, _ in rows} == expected_roots
            and all(re.fullmatch(r'[a-f0-9]{64}', ref) for _, _, ref in rows)
            and len({ref for _, _, ref in rows}) == len(rows),
            'Technical custody or source changed; preserve target',
        )
    else:
        raise ValueError('Unqualified technical custody baseline')
    _require_preflight_state(project, cluster, source, image, state)
    require(
        prior_custody(project, cluster, source, image, state) == prior and folder_identity() == first,
        'Technical custody or source changed; preserve target',
    )
    return baseline
