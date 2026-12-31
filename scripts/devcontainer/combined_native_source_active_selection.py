"""Protected current source catalog selection; never an execution admission."""

from __future__ import annotations

import fcntl
import json
import os
import posixpath
import secrets
import stat
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_source_owner_job import (
    ManagedSourceActivation,
    initial_enrollment_job_fingerprint,
    read_managed_source_activation,
    read_managed_source_enrollment_activation,
)
from scripts.devcontainer.combined_native_witness_producer import _scope_valid
from scripts.devcontainer.issuer_receipt import _write_once_public_receipt
from scripts.devcontainer.portable_docker import VOLUME, private_subpath

WRITER = Path('/run/kaori/native-source-active-writer')
READER = Path('/run/kaori/native-source-active')
ACTIVE = 'active.json'
SCHEMA = 'kaori.automation.native_source_active_selection.v1'


@dataclass(frozen=True, slots=True, repr=False)
class NativeActiveSourceSelection:
    scope: object
    catalog_fingerprint: str
    predecessor_fingerprint: str | None
    job_fingerprint: str
    intent_fingerprint: str
    package_fingerprint: str
    status_fingerprint: str
    execution_authorized: bool = False
    mutation_authorized: bool = False
    full_preflight_verified: bool = False


def _deny():
    return AutomationPilotDenied('Protected active source selection unavailable or incomplete')


def _subpath(scope):
    if not _scope_valid(scope):
        raise _deny()
    ref = sha256(canonical_statement(asdict(scope))).hexdigest()
    return private_subpath(scope.project, f'combined-independent-witness/source-active-selection/{ref}')


def active_source_selection_mount(scope, role):
    if role not in ('writer', 'reader'):
        raise _deny()
    target = WRITER if role == 'writer' else READER
    return f'type=volume,source={VOLUME},volume-subpath={_subpath(scope)},volume-nocopy,target={target}' + (
        ',readonly' if role == 'reader' else ''
    )


def _require_mount(scope, role):
    target = WRITER if role == 'writer' else READER
    suffix = '/volumes/' + VOLUME + '/_data/' + _subpath(scope)
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and (row[4] == str(target) or row[4].startswith(str(target) + '/'))
    ]
    info = target.lstat()
    required, forbidden = ('rw', 'ro') if role == 'writer' else ('ro', 'rw')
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


def _fd_current(scope, role, fd):
    _require_mount(scope, role)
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


def _open(scope, role):
    if role not in ('writer', 'reader') or (role == 'writer' and os.geteuid() != 0):
        raise _deny()
    _require_mount(scope, role)
    fd = os.open(WRITER if role == 'writer' else READER, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _fd_current(scope, role, fd)
        fcntl.flock(fd, (fcntl.LOCK_EX if role == 'writer' else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _record_name(fingerprint):
    if not _digest(fingerprint):
        raise _deny()
    return f'record-{fingerprint}.json'


def _wire(record):
    return canonical_statement({'schema': SCHEMA, **asdict(record)})


def _file_identity(info):
    return (info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns)


def _read(fd, name):
    before = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_uid != 0
        or stat.S_IMODE(before.st_mode) != 0o444
        or before.st_nlink != 1
        or not 0 < before.st_size <= 16384
    ):
        raise _deny()
    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(handle, 'rb') as source:
        if _file_identity(os.fstat(source.fileno())) != _file_identity(before):
            raise _deny()
        raw = source.read(16385)
        if len(raw) != before.st_size or _file_identity(os.fstat(source.fileno())) != _file_identity(before):
            raise _deny()
    if _file_identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != _file_identity(before):
        raise _deny()
    return raw


def _decode(raw, scope):
    body = json.loads(raw)
    if body.pop('schema') != SCHEMA or body.pop('scope') != asdict(scope):
        raise _deny()
    record = NativeActiveSourceSelection(scope=scope, **body)
    predecessor = record.predecessor_fingerprint
    if (
        _wire(record) != raw
        or not all(
            _digest(v)
            for v in (
                record.catalog_fingerprint,
                record.job_fingerprint,
                record.intent_fingerprint,
                record.package_fingerprint,
                record.status_fingerprint,
            )
        )
        or (predecessor is not None and (not _digest(predecessor) or predecessor == record.catalog_fingerprint))
        or record.job_fingerprint
        != (predecessor or initial_enrollment_job_fingerprint(scope, record.catalog_fingerprint))
        or any(
            v is not False
            for v in (record.execution_authorized, record.mutation_authorized, record.full_preflight_verified)
        )
    ):
        raise _deny()
    return record


def _current(fd, scope, pending=None):
    names = set(os.listdir(fd))
    if len(names) > 4096:
        raise _deny()
    if ACTIVE not in names:
        if not names or (
            pending is not None
            and pending.predecessor_fingerprint is None
            and names == {_record_name(pending.catalog_fingerprint)}
            and _read(fd, next(iter(names))) == _wire(pending)
        ):
            return None
        raise _deny()
    raw = _read(fd, ACTIVE)
    current = _decode(raw, scope)
    seen = {ACTIVE}
    item = current
    while True:
        name = _record_name(item.catalog_fingerprint)
        if name in seen or name not in names or _read(fd, name) != _wire(item):
            raise _deny()
        seen.add(name)
        if item.predecessor_fingerprint is None:
            break
        item = _decode(_read(fd, _record_name(item.predecessor_fingerprint)), scope)
    if names != seen:
        if pending is None or pending.predecessor_fingerprint != current.catalog_fingerprint:
            raise _deny()
        expected = _record_name(pending.catalog_fingerprint)
        if names != seen | {expected} or _read(fd, expected) != _wire(pending):
            raise _deny()
    return current


def read_active_source_selection(*, scope, read_scope):
    fd = None
    try:
        if read_scope() != scope:
            raise _deny()
        fd = _open(scope, 'reader')
        selected = _current(fd, scope)
        _fd_current(scope, 'reader', fd)
        if read_scope() != scope:
            raise _deny()
        return selected
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def _replace_active(fd, raw, verify):
    name = '.active-' + secrets.token_hex(16)
    staging = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=fd)
    try:
        with os.fdopen(staging, 'wb') as dest:
            dest.write(raw)
            dest.flush()
            os.fchmod(dest.fileno(), 0o444)
            os.fsync(dest.fileno())
        verify()
        os.replace(name, ACTIVE, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            pass


def select_managed_source_generation(*, scope, read_scope, activation_ports, initial):
    """Requalify committed job evidence, then compare-and-select under the fixed owner lock."""
    fd = None
    try:
        if type(initial) is not bool or read_scope() != scope:
            raise _deny()
        qualify = read_managed_source_enrollment_activation if initial else read_managed_source_activation
        activation = qualify(**activation_ports)
        if type(activation) is not ManagedSourceActivation or activation.scope != scope:
            raise _deny()
        predecessor = activation.predecessor_fingerprint
        if (predecessor is None) != initial:
            raise _deny()
        record = NativeActiveSourceSelection(
            scope,
            activation.successor_fingerprint,
            predecessor,
            predecessor or initial_enrollment_job_fingerprint(scope, activation.successor_fingerprint),
            activation.intent_fingerprint,
            activation.package_fingerprint,
            activation.status_fingerprint,
            activation.execution_authorized,
            activation.mutation_authorized,
            activation.full_preflight_verified,
        )
        raw = _wire(record)
        if _decode(raw, scope) != record:
            raise _deny()
        # Activation readback uses the independent package/status/job readers,
        # not the active selection. Repeat it under the writer lock before each
        # publication boundary rather than displacing a still-current predecessor.
        fd = _open(scope, 'writer')

        def verify():
            if qualify(**activation_ports) != activation:
                raise _deny()
            _fd_current(scope, 'writer', fd)
            if read_scope() != scope:
                raise _deny()

        current = _current(fd, scope, pending=record)
        if current == record:
            verify()
            return record
        if (None if current is None else current.catalog_fingerprint) != predecessor:
            raise _deny()

        verify()
        name = _record_name(record.catalog_fingerprint)
        if _write_once_public_receipt(fd, name, raw, verify) != raw:
            raise _deny()
        if _current(fd, scope, pending=record) != current:
            raise _deny()
        _replace_active(fd, raw, verify)
        if _current(fd, scope) != record:
            raise _deny()
        _fd_current(scope, 'writer', fd)
        if read_scope() != scope:
            raise _deny()
        return record
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def require_active_package_selection(package_read_ports, *, status_wire=None):
    """Catalog-bound consumers require the actual protected active generation.

    Existing pre-catalog packages have no managed selection and cannot claim
    this boundary; a mounted managed selector cannot be downgraded to legacy.
    Setup preparation before activation intentionally uses the package reader
    itself, not this consuming boundary.
    """
    from scripts.devcontainer.combined_native_installation_package import valid_native_package_read_ports

    try:
        if not valid_native_package_read_ports(package_read_ports):
            raise _deny()
        intent = package_read_ports['intent']
        catalog = intent.source_catalog_fingerprint
        if catalog is None:
            # Legacy compatibility before the managed installer is attached.
            # A mounted selector (even unreadable) must not be ignored.
            try:
                READER.lstat()
            except FileNotFoundError:
                return None
            raise _deny()
        selected = read_active_source_selection(scope=intent.scope, read_scope=package_read_ports['read_scope'])
        if (
            type(selected) is not NativeActiveSourceSelection
            or selected.scope != intent.scope
            or selected.catalog_fingerprint != catalog
            or selected.intent_fingerprint != intent.fingerprint
            or selected.package_fingerprint != package_read_ports['expected_fingerprint']
            or package_read_ports['read_source_catalog_fingerprint']() != catalog
            or _decode(_wire(selected), intent.scope) != selected
            or (
                status_wire is not None
                and (type(status_wire) is not bytes or sha256(status_wire).hexdigest() != selected.status_fingerprint)
            )
        ):
            raise _deny()
        return selected
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class ActiveSourceCatalog:
    selection: NativeActiveSourceSelection
    wire: bytes
    owner_public_key: bytes
    journal_fingerprint: str
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _journal_fingerprint(rows):
    return sha256(canonical_statement({name: sha256(raw).hexdigest() for name, raw in rows.items()})).hexdigest()


def active_catalog_reader_mounts(selection):
    """Exact protected public journal and per-purpose receipts; never App mounts."""
    from scripts.devcontainer import combined_native_source_identity as identity
    from scripts.devcontainer import combined_native_source_owner_job as job

    if type(selection) is not NativeActiveSourceSelection or _decode(_wire(selection), selection.scope) != selection:
        raise _deny()
    return (
        active_source_selection_mount(selection.scope, 'reader'),
        job.owner_job_mount(selection.scope, selection.job_fingerprint, 'reader'),
        *identity.source_identity_mounts(selection.scope, selection.catalog_fingerprint),
    )


def read_current_active_source_catalog(*, scope, read_scope, read_owner_key, clock, excluded_keys):
    """Recover signed current catalog from the exact immutable selected journal.

    The current digest comes from the independently protected active pointer,
    never from a caller or the signed receipt itself. This reader discloses
    no keys except public pins and is not provider proof or admission.
    """
    from scripts.devcontainer import combined_native_source_identity as identity
    from scripts.devcontainer import combined_native_source_owner_job as job
    from scripts.devcontainer.combined_native_witness_producer import _envelope

    fd = None
    try:
        selected = read_active_source_selection(scope=scope, read_scope=read_scope)
        if type(selected) is not NativeActiveSourceSelection or _decode(_wire(selected), scope) != selected:
            raise _deny()
        owner = read_owner_key()
        if type(owner) is not bytes or len(owner) != 32:
            raise _deny()
        job._require_mount(scope, selected.job_fingerprint, 'reader')
        fd = os.open(job.READER, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        names = sorted((*job._RECORD, job.ACTIVATION))

        def current():
            job._fd_current(scope, selected.job_fingerprint, 'reader', fd)
            if (
                sorted(os.listdir(fd)) != names
                or read_scope() != scope
                or read_owner_key() != owner
                or read_active_source_selection(scope=scope, read_scope=read_scope) != selected
            ):
                raise _deny()

        current()
        claim = _read(fd, job.CLAIM)
        wire = _read(fd, job.SUCCESSOR)
        marker = canonical_statement(
            {
                'schema': job.SCHEMA,
                'claim_sha256': sha256(claim).hexdigest(),
                'successor_sha256': selected.catalog_fingerprint,
            }
        )
        if sha256(wire).hexdigest() != selected.catalog_fingerprint or _read(fd, job.COMMIT) != marker:
            raise _deny()
        selection_ports = dict(
            scope=scope,
            read_scope=read_scope,
            read_owner_key=read_owner_key,
            read_catalog=lambda: wire,
            read_expected_fingerprint=lambda: selected.catalog_fingerprint,
            clock=clock,
            excluded_keys=excluded_keys,
        )
        identity.plan_native_source_generation(**selection_ports)
        if selected.predecessor_fingerprint is None:
            approval = selected.catalog_fingerprint
            if claim != job._initial_claim(scope, owner, selected.catalog_fingerprint):
                raise _deny()
        else:
            approval = job.renewal_selection_fingerprint(**selection_ports)
            payload, _ = _envelope(wire, 16384)
            expected_claim = canonical_statement(
                {
                    'schema': job.SCHEMA,
                    'scope': asdict(scope),
                    'predecessor_fingerprint': selected.predecessor_fingerprint,
                    'approval_fingerprint': approval,
                    'owner_public_key': owner.hex(),
                    'successor_expires_at': payload['expires_at'],
                }
            )
            if claim != expected_claim:
                raise _deny()
        activation = ManagedSourceActivation(
            scope,
            selected.predecessor_fingerprint,
            selected.catalog_fingerprint,
            selected.intent_fingerprint,
            selected.package_fingerprint,
            selected.status_fingerprint,
        )
        expected_activation = canonical_statement(
            {
                'schema': job.SCHEMA,
                'operation': 'select_verified_generation',
                **asdict(activation),
                'approval_fingerprint': approval,
            }
        )
        if _read(fd, job.ACTIVATION) != expected_activation:
            raise _deny()
        current()
        if (
            _read(fd, job.CLAIM) != claim
            or _read(fd, job.SUCCESSOR) != wire
            or _read(fd, job.COMMIT) != marker
            or _read(fd, job.ACTIVATION) != expected_activation
        ):
            raise _deny()
        identity.plan_native_source_generation(**selection_ports)
        current()
        fingerprint = _journal_fingerprint(
            {
                job.CLAIM: claim,
                job.SUCCESSOR: wire,
                job.COMMIT: marker,
                job.ACTIVATION: expected_activation,
            }
        )
        return ActiveSourceCatalog(selected, wire, owner, fingerprint)
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def bind_current_active_source_catalog(**ports):
    """Pin qualified immutable bytes, recheck actual mounts and freshness on every read."""
    from app.infrastructure_automation.remote_result_handoff import _timestamp
    from scripts.devcontainer import combined_native_source_owner_job as job
    from scripts.devcontainer.combined_native_witness_producer import _envelope

    baseline = read_current_active_source_catalog(**ports)
    scope, selected = ports['scope'], baseline.selection
    payload, _ = _envelope(baseline.wire, 16384)
    issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])

    def current():
        fd = None
        try:

            def scope_current():
                if (
                    ports['read_scope']() != scope
                    or ports['read_owner_key']() != baseline.owner_public_key
                    or not issued <= ports['clock']() < expires
                    or read_active_source_selection(scope=scope, read_scope=ports['read_scope']) != selected
                ):
                    raise _deny()

            scope_current()
            job._require_mount(scope, selected.job_fingerprint, 'reader')
            fd = os.open(job.READER, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            job._fd_current(scope, selected.job_fingerprint, 'reader', fd)
            names = sorted((*job._RECORD, job.ACTIVATION))
            if sorted(os.listdir(fd)) != names:
                raise _deny()
            rows = {name: _read(fd, name) for name in names}
            if (
                rows[job.SUCCESSOR] != baseline.wire
                or _journal_fingerprint(rows) != baseline.journal_fingerprint
                or sorted(os.listdir(fd)) != names
            ):
                raise _deny()
            job._fd_current(scope, selected.job_fingerprint, 'reader', fd)
            scope_current()
            return baseline
        except Exception:
            raise _deny() from None
        finally:
            if fd is not None:
                os.close(fd)

    return {
        'read_catalog': lambda: current().wire,
        'read_catalog_fingerprint': lambda: current().selection.catalog_fingerprint,
    }


def bind_active_source_package_read_ports(package_read_ports):
    """Runtime controller consumes only actual selected catalog/provider readbacks.

    Protected native scope, installed owner and native key metadata remain the
    existing independent ports. Replace, rather than accept, arbitrary catalog
    or provider callbacks at the managed consuming boundary.
    """
    from scripts.devcontainer import combined_native_source_identity as identity
    from scripts.devcontainer.combined_native_installation_package import valid_native_package_read_ports

    try:
        if not valid_native_package_read_ports(package_read_ports):
            raise _deny()
        intent = package_read_ports['intent']
        if intent.source_catalog_fingerprint is None:
            require_active_package_selection(package_read_ports)
            return package_read_ports

        def owner():
            value = package_read_ports['read_owner_authorities']()
            if (
                type(value) is not tuple
                or len(value) != 2
                or type(value[1]) is not tuple
                or (value[0], tuple(sorted(value[1]))) != (intent.deployment_root, intent.excluded_keys)
            ):
                raise _deny()
            return value[0]

        read_scope = package_read_ports['read_scope']
        clock = package_read_ports['clock']
        catalog = bind_current_active_source_catalog(
            scope=intent.scope,
            read_scope=read_scope,
            read_owner_key=owner,
            clock=clock,
            excluded_keys=intent.excluded_keys,
        )
        expectation = identity.bind_native_source_expectation_catalog(
            scope=intent.scope,
            read_scope=read_scope,
            read_owner_key=owner,
            read_catalog=catalog['read_catalog'],
            read_expected_fingerprint=catalog['read_catalog_fingerprint'],
            clock=clock,
            excluded_keys=intent.excluded_keys,
        )
        read_source = identity.bind_native_provider_source_reader(
            scope=intent.scope,
            read_scope=read_scope,
            read_expectation=expectation,
            read_native_pin=package_read_ports['read_native_pin'],
            clock=clock,
            excluded_keys=(intent.deployment_root, *intent.excluded_keys),
        )
        rebound = {
            **package_read_ports,
            'read_provider_source': read_source,
            'read_source_catalog_fingerprint': catalog['read_catalog_fingerprint'],
        }
        require_active_package_selection(rebound)
        return rebound
    except Exception:
        raise _deny() from None
