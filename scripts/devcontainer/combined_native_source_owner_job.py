"""Durable protected owner job for a same-scope source renewal.

The existing owner approval and native signer are separate protected ports.
The journal contains public evidence only, never the owner key or a token.
An uncertain signing attempt or partial record is preserved and refused;
only an exact committed successor can be recovered without signing again.
No job dispatch, application route, provider enrollment or execution here.
"""

from __future__ import annotations

import fcntl
import json
import os
import posixpath
import stat
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_setup_status import parse_setup_status
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_source_identity as identity
from scripts.devcontainer.combined_native_installation_delivery import read_public_package
from scripts.devcontainer.combined_native_installation_package import (
    NativeInstallationPackage,
    valid_native_package_read_ports,
)
from scripts.devcontainer.combined_native_setup_status_delivery import read_installed_setup_status
from scripts.devcontainer.combined_native_witness_producer import _envelope, _scope_valid
from scripts.devcontainer.issuer_receipt import _read_public_install_file, _write_once_public_receipt
from scripts.devcontainer.portable_docker import VOLUME, private_subpath

WRITER = Path('/run/kaori/native-source-owner-job-writer')
READER = Path('/run/kaori/native-source-owner-job')
CLAIM = 'claim.json'
SUCCESSOR = 'successor.json'
COMMIT = 'successor.commit'
ACTIVATION = 'activation.json'
_RECORD = sorted((CLAIM, SUCCESSOR, COMMIT))
SCHEMA = 'kaori.automation.native_source_owner_renewal_job.v1'


@dataclass(frozen=True, slots=True, repr=False)
class ManagedSourceRenewal:
    scope: object
    predecessor_fingerprint: str
    successor_fingerprint: str
    approval_fingerprint: str
    wire: bytes
    state: str = 'prepared'
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _deny():
    return AutomationPilotDenied('Protected source owner job unavailable or incomplete; preserve attempt')


def _subpath(scope, predecessor):
    if not _scope_valid(scope) or not _digest(predecessor):
        raise _deny()
    ref = sha256(canonical_statement(asdict(scope))).hexdigest()
    return private_subpath(scope.project, f'combined-independent-witness/source-owner-job/{ref}/{predecessor}')


def owner_job_mount(scope, predecessor, role):
    if role not in ('writer', 'reader'):
        raise _deny()
    target = WRITER if role == 'writer' else READER
    return (
        f'type=volume,source={VOLUME},volume-subpath={_subpath(scope, predecessor)},'
        f'volume-nocopy,target={target}' + (',readonly' if role == 'reader' else '')
    )


def _require_mount(scope, predecessor, role):
    target = WRITER if role == 'writer' else READER
    suffix = '/volumes/' + VOLUME + '/_data/' + _subpath(scope, predecessor)
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and (row[4] == str(target) or row[4].startswith(str(target) + '/'))
    ]
    required, forbidden = ('rw', 'ro') if role == 'writer' else ('ro', 'rw')
    info = target.lstat()
    if (
        len(rows) != 1
        or rows[0][4] != str(target)
        or not rows[0][3].endswith(suffix)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or required not in rows[0][5].split(',')
        or forbidden in rows[0][5].split(',')
        or target.resolve(strict=True) != target
        or info.st_uid != 0
        or not stat.S_ISDIR(info.st_mode)
        or info.st_mode & 0o022
        or bool(os.statvfs(target).f_flag & os.ST_RDONLY) != (role == 'reader')
    ):
        raise _deny()


def _fd_current(scope, predecessor, role, fd):
    _require_mount(scope, predecessor, role)
    target = WRITER if role == 'writer' else READER
    actual, path = os.fstat(fd), target.lstat()
    if (
        (actual.st_dev, actual.st_ino) != (path.st_dev, path.st_ino)
        or not stat.S_ISDIR(actual.st_mode)
        or actual.st_uid != 0
        or actual.st_mode & 0o022
        or bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY) != (role == 'reader')
    ):
        raise _deny()


def _open(scope, predecessor, role):
    if os.geteuid() != 0:
        raise _deny()
    _require_mount(scope, predecessor, role)
    target = WRITER if role == 'writer' else READER
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _fd_current(scope, predecessor, role, fd)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read(fd, name):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if stat.S_IMODE(info.st_mode) != 0o444 or info.st_nlink != 1:
        raise _deny()
    return _read_public_install_file(fd, name, 16384)


def _selection(*, scope, read_scope, read_owner_key, read_catalog, read_expected_fingerprint, clock, excluded_keys):
    owner, fingerprint, wire = read_owner_key(), read_expected_fingerprint(), read_catalog()
    plan = identity.plan_native_source_generation(
        scope=scope,
        read_scope=read_scope,
        read_owner_key=read_owner_key,
        read_catalog=read_catalog,
        read_expected_fingerprint=read_expected_fingerprint,
        clock=clock,
        excluded_keys=excluded_keys,
    )
    if (
        not _digest(fingerprint)
        or sha256(wire).hexdigest() != fingerprint
        or plan.catalog_fingerprint != fingerprint
        or read_scope() != scope
        or read_owner_key() != owner
        or read_catalog() != wire
        or read_expected_fingerprint() != fingerprint
    ):
        raise _deny()
    payload, _ = _envelope(wire, 16384)
    approval = sha256(
        canonical_statement(
            {
                'schema': SCHEMA,
                'operation': 'renew_exact_existing_sources',
                'scope': asdict(scope),
                'owner_public_key': owner.hex(),
                'sources': payload['sources'],
                'maximum_lifetime_seconds': 86400,
                'execution_authorized': False,
                'mutation_authorized': False,
            }
        )
    ).hexdigest()
    return owner, fingerprint, wire, approval


def renewal_selection_fingerprint(**ports):
    """Stable exact same-source scope approval, not an approval or signer."""
    try:
        return _selection(**ports)[3]
    except Exception:
        raise _deny() from None


def _managed_source_renewal(
    *,
    scope,
    read_scope,
    read_owner_key,
    read_catalog,
    read_expected_fingerprint,
    read_native_pin,
    clock,
    expires_at,
    sign_owner,
    excluded_keys,
    read_renewal_approval,
    role,
    successor_wire=None,
    read_successor_approval=None,
    read_active_fingerprint=None,
):
    """One durable renewal for the current predecessor, no automatic retry."""
    fd = None
    try:
        selection_ports = dict(
            scope=scope,
            read_scope=read_scope,
            read_owner_key=read_owner_key,
            read_catalog=read_catalog,
            read_expected_fingerprint=read_expected_fingerprint,
            clock=clock,
            excluded_keys=excluded_keys,
        )
        selection = _selection(**selection_ports)
        owner, predecessor, prior_wire, approval = selection
        previous, _ = _envelope(prior_wire, 16384)
        adopting = successor_wire is not None
        approved_successor = None
        if adopting:
            if (
                type(successor_wire) is not bytes
                or not callable(read_successor_approval)
                or not callable(read_active_fingerprint)
                or sign_owner is not None
            ):
                raise _deny()
            approved_successor = sha256(successor_wire).hexdigest()
        elif read_successor_approval is not None or read_active_fingerprint is not None:
            raise _deny()
        if read_renewal_approval() != approval:
            raise _deny()
        claim = canonical_statement(
            {
                'schema': SCHEMA,
                'scope': asdict(scope),
                'predecessor_fingerprint': predecessor,
                'approval_fingerprint': approval,
                'owner_public_key': owner.hex(),
                'successor_expires_at': expires_at.isoformat(),
            }
        )

        def current():
            if _selection(**selection_ports) != selection or read_renewal_approval() != approval:
                raise _deny()
            if adopting and (
                read_successor_approval() != approved_successor or read_active_fingerprint() != predecessor
            ):
                raise _deny()
            if fd is not None:
                _fd_current(scope, predecessor, role, fd)

        def prior_sources():
            current()
            expectation = identity.bind_native_source_expectation_catalog(**selection_ports)
            read = identity.bind_native_provider_source_reader(
                scope=scope,
                read_scope=read_scope,
                read_expectation=expectation,
                read_native_pin=read_native_pin,
                clock=clock,
                excluded_keys=(owner, *excluded_keys),
            )
            if any(read(p) != expectation(p).source for p in sorted(PURPOSES)):
                raise _deny()
            current()

        def qualify_successor(wire):
            current()
            successor, _ = _envelope(wire, 16384)
            digest = sha256(wire).hexdigest()
            if (
                (adopting and (wire != successor_wire or digest != approved_successor))
                or digest == predecessor
                or {k: v for k, v in successor.items() if k not in ('issued_at', 'expires_at')}
                != {k: v for k, v in previous.items() if k not in ('issued_at', 'expires_at')}
                or _timestamp(successor['expires_at']) != expires_at
                or not _timestamp(previous['expires_at']) < expires_at
                or not _timestamp(previous['issued_at'])
                <= _timestamp(successor['issued_at'])
                < _timestamp(previous['expires_at'])
            ):
                raise _deny()
            read = identity.bind_native_source_expectation_catalog(
                **{**selection_ports, 'read_catalog': lambda: wire, 'read_expected_fingerprint': lambda: digest}
            )
            if any(read(p).catalog_fingerprint != digest for p in sorted(PURPOSES)):
                raise _deny()
            prior_sources()
            return ManagedSourceRenewal(scope, predecessor, digest, approval, wire)

        def marker(wire):
            return canonical_statement(
                {
                    'schema': SCHEMA,
                    'claim_sha256': sha256(claim).hexdigest(),
                    'successor_sha256': sha256(wire).hexdigest(),
                }
            )

        current()
        fd = _open(scope, predecessor, role)
        fcntl.flock(fd, (fcntl.LOCK_EX if role == 'writer' else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        current()
        names = sorted(os.listdir(fd))
        if names:
            if names != _RECORD or _read(fd, CLAIM) != claim:
                raise _deny()
            candidate = _read(fd, SUCCESSOR)
            if _read(fd, COMMIT) != marker(candidate):
                raise _deny()
            result = qualify_successor(candidate)
            if sorted(os.listdir(fd)) != _RECORD or _read(fd, SUCCESSOR) != candidate:
                raise _deny()
            current()
            return result

        if role != 'writer' or (not adopting and not callable(sign_owner)):
            raise _deny()

        def claim_once():
            current()
            if os.listdir(fd) or _write_once_public_receipt(fd, CLAIM, claim, current) != claim:
                raise _deny()
            if sorted(os.listdir(fd)) != [CLAIM] or _read(fd, CLAIM) != claim:
                raise _deny()
            current()

        def once(statement):
            claim_once()
            return sign_owner(statement)

        if adopting:
            # The exact stock host signer has already durably issued the
            # successor. Verify it and its live prior sources before the
            # first local write; never request a second signature.
            result = qualify_successor(successor_wire)
            claim_once()
            successor = successor_wire
        else:
            successor = identity.renew_native_source_catalog(
                **selection_ports, read_native_pin=read_native_pin, expires_at=expires_at, sign_owner=once
            )
            result = qualify_successor(successor)
        if sorted(os.listdir(fd)) != [CLAIM] or _read(fd, CLAIM) != claim:
            raise _deny()
        if _write_once_public_receipt(fd, SUCCESSOR, successor, current) != successor:
            raise _deny()

        def before_commit():
            if _read(fd, CLAIM) != claim or _read(fd, SUCCESSOR) != successor:
                raise _deny()
            qualify_successor(successor)
            current()

        before_commit()
        if _write_once_public_receipt(fd, COMMIT, marker(successor), before_commit) != marker(successor):
            raise _deny()
        if sorted(os.listdir(fd)) != _RECORD or _read(fd, COMMIT) != marker(successor):
            raise _deny()
        _fd_current(scope, predecessor, role, fd)
        return result
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def prepare_managed_source_renewal(**ports):
    return _managed_source_renewal(role='writer', **ports)


def read_prepared_managed_source_renewal(**ports):
    """Recover only a committed exact successor through read-only journal."""
    return _managed_source_renewal(role='reader', sign_owner=None, **ports)


def adopt_signed_managed_source_renewal(**ports):
    """Write the exact independently approved, already signed successor once."""
    return _managed_source_renewal(role='writer', sign_owner=None, **ports)


def read_adopted_managed_source_renewal(**ports):
    """Independently requalify that exact committed successor without writing."""
    return _managed_source_renewal(role='reader', sign_owner=None, **ports)


@dataclass(frozen=True, slots=True, repr=False)
class ManagedSourceActivation:
    scope: object
    predecessor_fingerprint: str | None
    successor_fingerprint: str
    intent_fingerprint: str
    package_fingerprint: str
    status_fingerprint: str
    execution_authorized: bool = False
    mutation_authorized: bool = False
    full_preflight_verified: bool = False


def _source_activation(
    *,
    scope,
    read_scope,
    read_owner_key,
    read_catalog,
    read_expected_fingerprint,
    read_native_pin,
    clock,
    excluded_keys,
    package_read_ports,
    read_role_mounts,
    role,
    read_renewal_approval=None,
    read_successor_approval=None,
    read_enrollment_approval=None,
    read_active_catalog_fingerprint=None,
    initial=False,
):
    fd = None
    try:
        selection_ports = dict(
            scope=scope,
            read_scope=read_scope,
            read_owner_key=read_owner_key,
            read_catalog=read_catalog,
            read_expected_fingerprint=read_expected_fingerprint,
            clock=clock,
            excluded_keys=excluded_keys,
        )
        selected = _selection(**selection_ports)
        owner, selected_digest, prior_wire, approval = selected
        previous, _ = _envelope(prior_wire, 16384)
        if initial:
            if not callable(read_enrollment_approval) or not callable(read_active_catalog_fingerprint):
                raise _deny()
            predecessor = None
            journal_key = initial_enrollment_job_fingerprint(scope, selected_digest)
            approval = selected_digest
            read_successor_approval = read_enrollment_approval
        else:
            if not callable(read_renewal_approval) or not callable(read_successor_approval):
                raise _deny()
            predecessor = selected_digest
            journal_key = predecessor

        def current():
            if _selection(**selection_ports) != selected:
                raise _deny()
            if initial:
                # Independent selection CAS owns current-generation state. The writer
                # must prove initial absence before committing the activation marker;
                # a reader only requalifies an already committed marker.
                if read_enrollment_approval() != selected_digest or (
                    role == 'writer' and read_active_catalog_fingerprint() is not None
                ):
                    raise _deny()
            elif read_renewal_approval() != approval:
                raise _deny()
            if fd is not None:
                _fd_current(scope, journal_key, role, fd)

        current()
        fd = _open(scope, journal_key, role)
        fcntl.flock(fd, (fcntl.LOCK_EX if role == 'writer' else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        current()
        names = sorted(os.listdir(fd))
        if names not in (_RECORD, sorted((*_RECORD, ACTIVATION))):
            raise _deny()
        claim = _read(fd, CLAIM)
        claim_body = json.loads(claim)
        successor_wire = _read(fd, SUCCESSOR)
        successor = sha256(successor_wire).hexdigest()
        marker = canonical_statement(
            {'schema': SCHEMA, 'claim_sha256': sha256(claim).hexdigest(), 'successor_sha256': successor}
        )
        body, _ = _envelope(successor_wire, 16384)
        if _read(fd, COMMIT) != marker or read_successor_approval() != successor:
            raise _deny()
        if initial:
            if claim != _initial_claim(scope, owner, selected_digest) or successor_wire != prior_wire:
                raise _deny()
        elif (
            canonical_statement(claim_body) != claim
            or set(claim_body)
            != {
                'schema',
                'scope',
                'predecessor_fingerprint',
                'approval_fingerprint',
                'owner_public_key',
                'successor_expires_at',
            }
            or claim_body['schema'] != SCHEMA
            or claim_body['scope'] != asdict(scope)
            or claim_body['predecessor_fingerprint'] != predecessor
            or claim_body['approval_fingerprint'] != approval
            or claim_body['owner_public_key'] != owner.hex()
            or successor == predecessor
            or {k: v for k, v in body.items() if k not in ('issued_at', 'expires_at')}
            != {k: v for k, v in previous.items() if k not in ('issued_at', 'expires_at')}
            or body['expires_at'] != claim_body['successor_expires_at']
            or not _timestamp(previous['issued_at'])
            <= _timestamp(body['issued_at'])
            < _timestamp(previous['expires_at'])
            < _timestamp(body['expires_at'])
        ):
            raise _deny()

        def qualified():
            current()
            if (
                read_successor_approval() != successor
                or _read(fd, CLAIM) != claim
                or _read(fd, SUCCESSOR) != successor_wire
                or _read(fd, COMMIT) != marker
                or not valid_native_package_read_ports(package_read_ports)
            ):
                raise _deny()
            expectation = identity.bind_native_source_expectation_catalog(
                **{
                    **selection_ports,
                    'read_catalog': lambda: successor_wire,
                    'read_expected_fingerprint': read_successor_approval,
                }
            )
            read_source = identity.bind_native_provider_source_reader(
                scope=scope,
                read_scope=read_scope,
                read_expectation=expectation,
                read_native_pin=read_native_pin,
                clock=clock,
                excluded_keys=(owner, *excluded_keys),
            )
            sources = tuple(s for p in sorted(PURPOSES) if (s := read_source(p)) is not None)
            intent = package_read_ports['intent']
            if (
                intent.scope != scope
                or intent.deployment_root != owner
                or intent.source_catalog_fingerprint != successor
                or package_read_ports['read_source_catalog_fingerprint']() != successor
                or intent.sources != sources
                or package_read_ports['read_approval']() != intent.fingerprint
            ):
                raise _deny()
            installed = read_public_package(**package_read_ports)
            if type(installed) is not NativeInstallationPackage or installed.intent != intent:
                raise _deny()
            registered = sorted(s.purpose for s in sources)
            unavailable = sorted(PURPOSES - set(registered))
            if (
                sorted(row.purpose for row in installed.registry.registrations) != registered
                or list(installed.registry.unavailable) != unavailable
                or read_role_mounts() != dict(installed.topology.roles)
            ):
                raise _deny()
            raw = read_installed_setup_status(package_read_ports=package_read_ports, read_role_mounts=read_role_mounts)
            status = parse_setup_status(raw)
            if (
                status['scope'] != asdict(scope)
                or status['intent_fingerprint'] != intent.fingerprint
                or status['package_fingerprint'] != package_read_ports['expected_fingerprint']
                or status['installation_fingerprint'] != installed.installation.fingerprint
                or status['registry_fingerprint'] != installed.registry.fingerprint
                or status['registered'] != registered
                or status['unavailable'] != unavailable
                or not _timestamp(status['issued_at']) <= clock() < _timestamp(status['expires_at'])
                or tuple(s for p in sorted(PURPOSES) if (s := read_source(p)) is not None) != sources
                or read_successor_approval() != successor
            ):
                raise _deny()
            result = ManagedSourceActivation(
                scope,
                predecessor,
                successor,
                intent.fingerprint,
                package_read_ports['expected_fingerprint'],
                sha256(raw).hexdigest(),
            )
            current()
            return result

        result = qualified()
        evidence = canonical_statement(
            {
                'schema': SCHEMA,
                'operation': 'select_verified_generation',
                **asdict(result),
                'approval_fingerprint': approval,
            }
        )

        def verify():
            if qualified() != result:
                raise _deny()
            current()

        if ACTIVATION in names:
            if _read(fd, ACTIVATION) != evidence:
                raise _deny()
            verify()
            return result
        if role != 'writer':
            raise _deny()
        verify()
        # This marker is the protected selection commit, NOT a runtime launch.
        if _write_once_public_receipt(fd, ACTIVATION, evidence, verify) != evidence:
            raise _deny()
        if sorted(os.listdir(fd)) != sorted((*_RECORD, ACTIVATION)) or _read(fd, ACTIVATION) != evidence:
            raise _deny()
        _fd_current(scope, journal_key, role, fd)
        return result
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def commit_managed_source_activation(**ports):
    """Commit selection only after separately approved exact installed readback."""
    return _source_activation(role='writer', **ports)


def read_managed_source_activation(**ports):
    """Independent read-only selector, never creates or starts anything."""
    return _source_activation(role='reader', **ports)


def commit_managed_source_enrollment_activation(**ports):
    """Initial generation selection requires still-authoritative absence."""
    return _source_activation(role='writer', initial=True, **ports)


def read_managed_source_enrollment_activation(**ports):
    return _source_activation(role='reader', initial=True, **ports)


@dataclass(frozen=True, slots=True, repr=False)
class ManagedSourceEnrollment:
    scope: object
    catalog_fingerprint: str
    job_fingerprint: str
    wire: bytes
    predecessor_fingerprint: None = None
    state: str = 'prepared'
    execution_authorized: bool = False
    mutation_authorized: bool = False


def initial_enrollment_job_fingerprint(scope, catalog_fingerprint):
    if not _scope_valid(scope) or not _digest(catalog_fingerprint):
        raise _deny()
    return sha256(
        canonical_statement(
            {
                'schema': SCHEMA,
                'operation': 'initial_enrollment',
                'scope': asdict(scope),
                'catalog_fingerprint': catalog_fingerprint,
            }
        )
    ).hexdigest()


def initial_enrollment_job_mount(scope, catalog_fingerprint, role):
    return owner_job_mount(scope, initial_enrollment_job_fingerprint(scope, catalog_fingerprint), role)


def _initial_claim(scope, owner, fingerprint):
    return canonical_statement(
        {
            'schema': SCHEMA,
            'scope': asdict(scope),
            'operation': 'initial_enrollment',
            'predecessor_fingerprint': None,
            'catalog_fingerprint': fingerprint,
            'approval_fingerprint': fingerprint,
            'owner_public_key': owner.hex(),
        }
    )


def _managed_source_enrollment(
    *,
    scope,
    read_scope,
    read_owner_key,
    read_catalog,
    read_expected_fingerprint,
    clock,
    excluded_keys,
    read_enrollment_approval,
    read_active_catalog_fingerprint,
    role,
):
    """Prepare exact owner-approved initial catalog; no signer or enrollment."""
    fd = None
    try:
        ports = dict(
            scope=scope,
            read_scope=read_scope,
            read_owner_key=read_owner_key,
            read_catalog=read_catalog,
            read_expected_fingerprint=read_expected_fingerprint,
            clock=clock,
            excluded_keys=excluded_keys,
        )
        selection = _selection(**ports)
        owner, fingerprint, wire, _ = selection
        key = initial_enrollment_job_fingerprint(scope, fingerprint)
        claim = _initial_claim(scope, owner, fingerprint)
        commit = canonical_statement(
            {'schema': SCHEMA, 'claim_sha256': sha256(claim).hexdigest(), 'successor_sha256': fingerprint}
        )

        def check():
            if (
                _selection(**ports) != selection
                or read_enrollment_approval() != fingerprint
                or read_active_catalog_fingerprint() is not None
            ):
                raise _deny()
            if fd is not None:
                _fd_current(scope, key, role, fd)

        check()
        fd = _open(scope, key, role)
        fcntl.flock(fd, (fcntl.LOCK_EX if role == 'writer' else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        check()

        def exact():
            if (
                sorted(os.listdir(fd)) != _RECORD
                or _read(fd, CLAIM) != claim
                or _read(fd, SUCCESSOR) != wire
                or _read(fd, COMMIT) != commit
            ):
                raise _deny()
            _fd_current(scope, key, role, fd)

        if os.listdir(fd):
            exact()
            check()
            exact()
            return ManagedSourceEnrollment(scope, fingerprint, key, wire)
        if role != 'writer':
            raise _deny()
        if _write_once_public_receipt(fd, CLAIM, claim, check) != claim:
            raise _deny()
        if _write_once_public_receipt(fd, SUCCESSOR, wire, check) != wire:
            raise _deny()

        def before_commit():
            if _read(fd, CLAIM) != claim or _read(fd, SUCCESSOR) != wire:
                raise _deny()
            check()

        if _write_once_public_receipt(fd, COMMIT, commit, before_commit) != commit:
            raise _deny()
        exact()
        return ManagedSourceEnrollment(scope, fingerprint, key, wire)
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def prepare_managed_source_enrollment(**ports):
    return _managed_source_enrollment(role='writer', **ports)


def read_prepared_managed_source_enrollment(**ports):
    return _managed_source_enrollment(role='reader', **ports)
