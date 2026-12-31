"""Installer-only readback of an independently admitted native source identity.

An authenticated owner read port independently resolves the exact source
expectation and the current native pin. An existing source adapter can
supply a narrow signed public identity receipt. This module reads it from a
fixed protected mount and returns the canonical installation intent port.
A protected writer may deliver a previously authenticated signed receipt.
The restricted producer signs only a verified current owner-selected native
source identity, never an arbitrary statement. No source is provisioned,
mounted or activated here.
"""

from __future__ import annotations

import fcntl
import os
import posixpath
import stat
from dataclasses import asdict, dataclass
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from app.security.authority_files import read_authority_file
from scripts.devcontainer.combined_native_installation_package import NativeProviderSource, _window
from scripts.devcontainer.combined_native_witness_producer import (
    NativePublicPin,
    NativeWitnessScope,
    _envelope,
    _pin_valid,
    _scope_valid,
    _sign,
    _valid_signature,
)
from scripts.devcontainer.issuer_receipt import _read_public_install_file, _write_once_public_receipt
from scripts.devcontainer.portable_docker import VOLUME, private_subpath

SCHEMA = 'kaori.automation.combined_native_provider_source_identity.v2'
CATALOG_SCHEMA = 'kaori.automation.combined_native_source_catalog.v1'
FILE = 'source-identity.json'
COMMIT = 'source-identity.commit'
_RECORD_FILES = sorted((FILE, COMMIT))
IDENTITY_PATHS = {purpose: Path('/run/kaori/combined-native-source-identity') / purpose for purpose in sorted(PURPOSES)}
_WRITER_PATH = Path('/run/kaori/combined-native-source-identity-writer')


@dataclass(frozen=True, slots=True, repr=False)
class NativeProviderExpectation:
    """Current authenticated deployment-owner configuration, never UI input.

    Unavailable denotes successful authoritative enumeration of absence; a
    failed/unknown read must raise, not return an unavailable expectation.
    """

    scope: NativeWitnessScope
    purpose: str
    state: str
    source: NativeProviderSource | None
    catalog_fingerprint: str


def _deny():
    return AutomationPilotDenied('Independent native provider source identity unavailable or unqualified')


def _subpath(scope, purpose, catalog_fingerprint):
    if not _scope_valid(scope) or purpose not in PURPOSES or not _digest(catalog_fingerprint):
        raise _deny()
    generation = sha256(canonical_statement(asdict(scope))).hexdigest()
    return private_subpath(
        scope.project, f'combined-independent-witness/source-identity/{generation}/{catalog_fingerprint}/{purpose}'
    )


def source_identity_mounts(scope, catalog_fingerprint):
    """Protected installer reads only; no worker or application mount."""
    return tuple(
        f'type=volume,source={VOLUME},volume-subpath={_subpath(scope, purpose, catalog_fingerprint)},volume-nocopy,target={path},readonly'
        for purpose, path in sorted(IDENTITY_PATHS.items())
    )


def source_identity_writer_mount(scope, purpose, catalog_fingerprint):
    """One exact purpose; never mount the entire enrollment cohort writable."""
    return f'type=volume,source={VOLUME},volume-subpath={_subpath(scope, purpose, catalog_fingerprint)},volume-nocopy,target={_WRITER_PATH}'


def _require_mount(scope, purpose, catalog_fingerprint):
    _require_identity_mount(scope, purpose, catalog_fingerprint, IDENTITY_PATHS[purpose], readonly=True)


def _require_identity_mount(scope, purpose, catalog_fingerprint, target, *, readonly):
    required, forbidden = ('ro', 'rw') if readonly else ('rw', 'ro')
    suffix = '/volumes/' + VOLUME + '/_data/' + _subpath(scope, purpose, catalog_fingerprint)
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
        or required not in rows[0][5].split(',')
        or forbidden in rows[0][5].split(',')
        or target.resolve(strict=True) != target
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or bool(os.statvfs(target).f_flag & os.ST_RDONLY) != readonly
    ):
        raise _deny()


def _qualified_expectation(expectation, scope, purpose, excluded_keys):
    if (
        type(expectation) is not NativeProviderExpectation
        or expectation.scope != scope
        or expectation.purpose != purpose
        or not _digest(expectation.catalog_fingerprint)
    ):
        raise _deny()
    source = expectation.source
    if expectation.state == 'unavailable' and source is None:
        return None
    if (
        expectation.state != 'registered'
        or type(source) is not NativeProviderSource
        or source.purpose != purpose
        or not _pin_valid(source.pin)
        or not _digest(source.source_fingerprint)
        or source.pin.public_key in excluded_keys
    ):
        raise _deny()
    return source


def _qualify_wire(wire, scope, source, now, catalog_fingerprint):
    payload, signature = _envelope(wire, 16384)
    if (
        set(payload)
        != {
            'schema',
            'scope',
            'purpose',
            'source_fingerprint',
            'catalog_fingerprint',
            'public_key',
            'authority_ref',
            'issued_at',
            'expires_at',
            'execution_authorized',
            'mutation_authorized',
        }
        or payload['schema'] != SCHEMA
        or canonical_statement({'scope': payload['scope']}) != canonical_statement({'scope': asdict(scope)})
        or payload['purpose'] != source.purpose
        or payload['source_fingerprint'] != source.source_fingerprint
        or not _digest(catalog_fingerprint)
        or payload['catalog_fingerprint'] != catalog_fingerprint
        or payload['public_key'] != source.pin.public_key.hex()
        or payload['authority_ref'] != source.pin.authority_ref
        or payload['execution_authorized'] is not False
        or payload['mutation_authorized'] is not False
    ):
        raise _deny()
    issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
    if not issued <= now < expires <= issued + timedelta(hours=24) or not _valid_signature(
        payload, signature, source.pin.public_key, now
    ):
        raise _deny()


def _commit_bytes(wire):
    return canonical_statement({'schema': SCHEMA, 'receipt_sha256': sha256(wire).hexdigest()})


def bind_native_provider_source_reader(*, scope, read_scope, read_expectation, read_native_pin, clock, excluded_keys):
    """Create the existing read_provider_source port; no registration authority.

    The owner expectation and native pin readers must be independently
    authenticated, current and scope-bound. A receipt cannot bootstrap its
    own trust: its key and implementation fingerprint must match both reads.
    Empty mount alone, missing inventory entry and transport errors refuse.
    """
    if (
        not _scope_valid(scope)
        or type(excluded_keys) is not tuple
        or any(type(key) is not bytes or len(key) != 32 for key in excluded_keys)
        or any(not callable(port) for port in (read_scope, read_expectation, read_native_pin, clock))
    ):
        raise _deny()

    def read(purpose):
        try:
            if purpose not in PURPOSES or read_scope() != scope:
                raise _deny()
            expectation = read_expectation(purpose)
            source = _qualified_expectation(expectation, scope, purpose, excluded_keys)
            expected_pin = source.pin if source else None
            if read_native_pin('provider:' + purpose) != expected_pin:
                raise _deny()
            target = IDENTITY_PATHS[purpose]
            expected_files = _RECORD_FILES if source else []
            _require_mount(scope, purpose, expectation.catalog_fingerprint)
            if sorted(os.listdir(target)) != expected_files:
                raise _deny()
            wire = None
            if source is not None:
                wire = read_authority_file(target, FILE)
                _qualify_wire(wire, scope, source, clock(), expectation.catalog_fingerprint)
                if read_authority_file(target, COMMIT) != _commit_bytes(wire):
                    raise _deny()
            _require_mount(scope, purpose, expectation.catalog_fingerprint)
            if (
                sorted(os.listdir(target)) != expected_files
                or (
                    source is not None
                    and (
                        read_authority_file(target, FILE) != wire
                        or read_authority_file(target, COMMIT) != _commit_bytes(wire)
                    )
                )
                or read_expectation(purpose) != expectation
                or read_native_pin('provider:' + purpose) != expected_pin
                or read_scope() != scope
            ):
                raise _deny()
            if source is not None:
                _qualify_wire(wire, scope, source, clock(), expectation.catalog_fingerprint)
            _require_mount(scope, purpose, expectation.catalog_fingerprint)
            return source
        except Exception:
            raise _deny() from None

    return read


def _require_writer_fd(scope, purpose, catalog_fingerprint, fd):
    _require_identity_mount(scope, purpose, catalog_fingerprint, _WRITER_PATH, readonly=False)
    info = os.fstat(fd)
    current = _WRITER_PATH.lstat()
    if (
        (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or os.fstatvfs(fd).f_flag & os.ST_RDONLY
    ):
        raise _deny()


def _open_identity_writer(scope, purpose, catalog_fingerprint):
    if os.geteuid() != 0:
        raise _deny()
    _require_identity_mount(scope, purpose, catalog_fingerprint, _WRITER_PATH, readonly=False)
    fd = os.open(_WRITER_PATH, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _require_writer_fd(scope, purpose, catalog_fingerprint, fd)
        return fd
    except BaseException:
        os.close(fd)
        raise


def publish_native_source_identity(
    wire, *, scope, purpose, read_scope, read_expectation, read_native_pin, clock, excluded_keys
):
    """Deliver pre-admitted public evidence; no signer, trust bootstrap or overwrite."""
    fd = None
    try:
        if (
            not _scope_valid(scope)
            or purpose not in PURPOSES
            or type(excluded_keys) is not tuple
            or any(type(key) is not bytes or len(key) != 32 for key in excluded_keys)
            or read_scope() != scope
        ):
            raise _deny()
        expectation = read_expectation(purpose)
        source = _qualified_expectation(expectation, scope, purpose, excluded_keys)
        if source is None:
            raise _deny()

        def check():
            if (
                read_scope() != scope
                or read_expectation(purpose) != expectation
                or read_native_pin('provider:' + purpose) != source.pin
                or read_scope() != scope
            ):
                raise _deny()
            _qualify_wire(wire, scope, source, clock(), expectation.catalog_fingerprint)
            if fd is not None:
                _require_writer_fd(scope, purpose, expectation.catalog_fingerprint, fd)

        check()
        fd = _open_identity_writer(scope, purpose, expectation.catalog_fingerprint)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check()

        def read(name):
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_IMODE(info.st_mode) != 0o444 or info.st_nlink != 1:
                raise _deny()
            return _read_public_install_file(fd, name, 16384)

        commit = _commit_bytes(wire)

        def exact_record():
            if sorted(os.listdir(fd)) != _RECORD_FILES or read(FILE) != wire or read(COMMIT) != commit:
                raise _deny()
            _require_writer_fd(scope, purpose, expectation.catalog_fingerprint, fd)

        names = os.listdir(fd)
        if names:
            # An incomplete receipt is not resumable merely because the owner
            # and native pin later become current. Preserve it for review.
            exact_record()
            check()
            exact_record()
            return 'already-recorded'

        if _write_once_public_receipt(fd, FILE, wire, check) != wire:
            raise _deny()

        def before_commit():
            if read(FILE) != wire:
                raise _deny()
            check()

        if os.listdir(fd) != [FILE]:
            raise _deny()
        before_commit()
        # The immutable digest marker is the commit point, written only after
        # receipt readback and fresh scope/pin/mount verification. Readers refuse
        # any standalone receipt or partial/conflicting publication.
        if _write_once_public_receipt(fd, COMMIT, commit, before_commit) != commit:
            raise _deny()
        exact_record()
        return 'published'
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def issue_native_source_identity(
    *,
    scope,
    purpose,
    assets,
    read_binding,
    sign,
    issued_at,
    expires_at,
    read_scope,
    read_expectation,
    read_native_pin,
    clock,
    excluded_keys,
    read_network_authority=None,
):
    """Issue the narrow receipt only from an independently enrolled source.

    The protected owner, source metadata and native pin read ports must be
    separately authenticated. The sole sign port is the admitted purpose's
    source signer; no arbitrary payload, key, or native enrollment is accepted.
    """
    try:
        # Import only in the native producer (not the portable receipt reader).
        from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
        from scripts.devcontainer.combined_linux_provider_port import source_manifest_fingerprint

        if (
            not _scope_valid(scope)
            or purpose not in PURPOSES
            or type(assets) is not tuple
            or len(assets) != 3
            or any(type(asset) is not str or not asset for asset in assets)
            or len(set(assets)) != 3
            or type(excluded_keys) is not tuple
            or any(type(key) is not bytes or len(key) != 32 for key in excluded_keys)
            or not _window(issued_at, expires_at, clock())
            or read_scope() != scope
        ):
            raise _deny()
        expectation = read_expectation(purpose)
        source = _qualified_expectation(expectation, scope, purpose, excluded_keys)
        if source is None:
            raise _deny()
        authority = None
        if read_network_authority is not None:
            if purpose != 'network_path_policy' or not callable(read_network_authority):
                raise _deny()
            authority = read_network_authority()
            if (
                type(authority) is not NetworkPolicyAuthority
                or authority.public_key in {*excluded_keys, source.pin.public_key}
                or authority.authority_ref == source.pin.authority_ref
            ):
                raise _deny()

        def current():
            if (
                read_scope() != scope
                or read_expectation(purpose) != expectation
                or read_native_pin('provider:' + purpose) != source.pin
                or not _window(issued_at, expires_at, clock())
            ):
                raise _deny()
            if source_manifest_fingerprint(
                purpose, assets, read_binding, network_authority=authority
            ) != source.source_fingerprint or (
                read_network_authority is not None and read_network_authority() != authority
            ):
                raise _deny()
            if (
                read_expectation(purpose) != expectation
                or read_native_pin('provider:' + purpose) != source.pin
                or read_scope() != scope
                or not _window(issued_at, expires_at, clock())
            ):
                raise _deny()

        current()
        payload = {
            'schema': SCHEMA,
            'scope': asdict(scope),
            'purpose': purpose,
            'source_fingerprint': source.source_fingerprint,
            'catalog_fingerprint': expectation.catalog_fingerprint,
            'public_key': source.pin.public_key.hex(),
            'authority_ref': source.pin.authority_ref,
            'issued_at': issued_at.isoformat(),
            'expires_at': expires_at.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
        current()

        def authorized_sign(statement):
            # Last checks after remote binding reads; never call the native
            # signer if the selection, pin, scope or freshness already drifted.
            if (
                read_expectation(purpose) != expectation
                or read_native_pin('provider:' + purpose) != source.pin
                or read_scope() != scope
                or not _window(issued_at, expires_at, clock())
                or (read_network_authority is not None and read_network_authority() != authority)
            ):
                raise _deny()
            return sign(statement)

        wire = _sign(payload, authorized_sign, source.pin.public_key, clock())
        current()
        _qualify_wire(wire, scope, source, clock(), expectation.catalog_fingerprint)
        return wire
    except Exception:
        raise _deny() from None


def bind_native_source_expectation_catalog(
    *, scope, read_scope, read_owner_key, read_catalog, read_expected_fingerprint, clock, excluded_keys
):
    """Resolve current authenticated owner selection, not authority from a receipt.

    The installed owner pin and exact approved catalog digest are independently
    supplied by protected installer ports. All purposes are enumerated; absence
    is explicit and no source key may be reused across owner, roles or purposes.
    """
    if (
        not _scope_valid(scope)
        or type(excluded_keys) is not tuple
        or any(type(key) is not bytes or len(key) != 32 for key in excluded_keys)
        or not all(
            callable(port) for port in (read_scope, read_owner_key, read_catalog, read_expected_fingerprint, clock)
        )
    ):
        raise _deny()

    def read(purpose):
        try:
            owner = read_owner_key()
            fingerprint = read_expected_fingerprint()
            wire = read_catalog()
            if (
                purpose not in PURPOSES
                or read_scope() != scope
                or type(owner) is not bytes
                or len(owner) != 32
                or owner in excluded_keys
                or not _digest(fingerprint)
                or type(wire) is not bytes
                or sha256(wire).hexdigest() != fingerprint
            ):
                raise _deny()
            payload, signature = _envelope(wire, 16384)
            if (
                set(payload)
                != {
                    'schema',
                    'scope',
                    'sources',
                    'issued_at',
                    'expires_at',
                    'execution_authorized',
                    'mutation_authorized',
                }
                or payload['schema'] != CATALOG_SCHEMA
                or canonical_statement({'scope': payload['scope']}) != canonical_statement({'scope': asdict(scope)})
                or payload['execution_authorized'] is not False
                or payload['mutation_authorized'] is not False
                or type(payload['sources']) is not dict
                or set(payload['sources']) != PURPOSES
                or not _window(_timestamp(payload['issued_at']), _timestamp(payload['expires_at']), clock())
                or not _valid_signature(payload, signature, owner, clock())
            ):
                raise _deny()
            keys, refs, source_fingerprints = {owner, *excluded_keys}, set(), set()
            expectations = {}
            for name, row in sorted(payload['sources'].items()):
                if row == {'state': 'unavailable'}:
                    expectations[name] = NativeProviderExpectation(scope, name, 'unavailable', None, fingerprint)
                    continue
                if (
                    type(row) is not dict
                    or set(row) != {'state', 'public_key', 'authority_ref', 'source_fingerprint'}
                    or row['state'] != 'registered'
                    or not _digest(row['public_key'])
                ):
                    raise _deny()
                pin = NativePublicPin(bytes.fromhex(row['public_key']), row['authority_ref'])
                source = NativeProviderSource(name, pin, row['source_fingerprint'])
                expectation = NativeProviderExpectation(scope, name, 'registered', source, fingerprint)
                _qualified_expectation(expectation, scope, name, tuple(keys))
                if pin.authority_ref in refs or source.source_fingerprint in source_fingerprints:
                    raise _deny()
                keys.add(pin.public_key)
                refs.add(pin.authority_ref)
                source_fingerprints.add(source.source_fingerprint)
                expectations[name] = expectation
            if (
                read_owner_key() != owner
                or read_expected_fingerprint() != fingerprint
                or read_catalog() != wire
                or read_scope() != scope
                or not _window(_timestamp(payload['issued_at']), _timestamp(payload['expires_at']), clock())
                or not _valid_signature(payload, signature, owner, clock())
            ):
                raise _deny()
            return expectations[purpose]
        except Exception:
            raise _deny() from None

    return read


def renew_native_source_catalog(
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
):
    """Prepare a successor of a still-current exact owner catalog, without activation.

    Only its validity window changes. The existing protected owner signer and
    independently approved predecessor digest are required. Requalify all
    prior committed source receipts and explicitly absent native pins. No new
    source, key, host or scope is selected, no prior record is overwritten, and
    the successor is not an approved active generation until the installer
    independently selects and qualifies its full receipt cohort.
    """
    try:
        owner = read_owner_key()
        predecessor = read_catalog()
        fingerprint = read_expected_fingerprint()
        if (
            not _scope_valid(scope)
            or read_scope() != scope
            or type(owner) is not bytes
            or len(owner) != 32
            or type(predecessor) is not bytes
            or not _digest(fingerprint)
            or sha256(predecessor).hexdigest() != fingerprint
        ):
            raise _deny()
        previous, _ = _envelope(predecessor, 16384)
        issued = clock()
        prior_expires = _timestamp(previous['expires_at'])
        if not _window(issued, expires_at, issued) or not issued < prior_expires < expires_at:
            raise _deny()

        def unchanged():
            if (
                read_scope() != scope
                or read_owner_key() != owner
                or read_catalog() != predecessor
                or read_expected_fingerprint() != fingerprint
                or not issued <= clock() < prior_expires
            ):
                raise _deny()

        def pinned_owner():
            unchanged()
            return owner

        def pinned_catalog():
            unchanged()
            return predecessor

        def pinned_digest():
            unchanged()
            return fingerprint

        def pinned_scope():
            unchanged()
            return scope

        read_expectation = bind_native_source_expectation_catalog(
            scope=scope,
            read_scope=pinned_scope,
            read_owner_key=pinned_owner,
            read_catalog=pinned_catalog,
            read_expected_fingerprint=pinned_digest,
            clock=clock,
            excluded_keys=excluded_keys,
        )
        read_source = bind_native_provider_source_reader(
            scope=scope,
            read_scope=pinned_scope,
            read_expectation=read_expectation,
            read_native_pin=read_native_pin,
            clock=clock,
            excluded_keys=(owner, *excluded_keys),
        )

        def current():
            unchanged()
            result = tuple(read_expectation(p) for p in sorted(PURPOSES))
            if any(read_source(item.purpose) != item.source for item in result):
                raise _deny()
            if tuple(read_expectation(p) for p in sorted(PURPOSES)) != result:
                raise _deny()
            unchanged()
            return result

        expected = current()
        successor = {**previous, 'issued_at': issued.isoformat(), 'expires_at': expires_at.isoformat()}

        def checked_sign(statement):
            if current() != expected:
                raise _deny()
            unchanged()
            return sign_owner(statement)

        wire = _sign(successor, checked_sign, owner, clock())
        if current() != expected:
            raise _deny()
        next_fingerprint = sha256(wire).hexdigest()
        next_read = bind_native_source_expectation_catalog(
            scope=scope,
            read_scope=pinned_scope,
            read_owner_key=pinned_owner,
            read_catalog=lambda: wire,
            read_expected_fingerprint=lambda: next_fingerprint,
            clock=clock,
            excluded_keys=excluded_keys,
        )
        for item in expected:
            renewed = next_read(item.purpose)
            if (renewed.scope, renewed.purpose, renewed.state, renewed.source) != (
                item.scope,
                item.purpose,
                item.state,
                item.source,
            ) or renewed.catalog_fingerprint != next_fingerprint:
                raise _deny()
        unchanged()
        return wire
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class NativeSourceGenerationPlan:
    scope: NativeWitnessScope
    catalog_fingerprint: str
    reader_mounts: tuple[str, ...]
    writer_mounts: tuple[tuple[str, str], ...]
    unavailable: tuple[str, ...]
    execution_authorized: bool = False
    mutation_authorized: bool = False


def plan_native_source_generation(
    *, scope, read_scope, read_owner_key, read_catalog, read_expected_fingerprint, clock, excluded_keys
):
    """Exact protected installer mount plan; no creation, sign or activation.

    Generation selection starts with the independently approved signed owner
    catalog. All four read-only slots are planned, but an unavailable purpose
    has no writable publication mount. Native signer/pin and receipt checks
    remain mandatory in their own roles before the generation can be consumed.
    """
    try:
        fingerprint = read_expected_fingerprint()
        if not _digest(fingerprint):
            raise _deny()
        read = bind_native_source_expectation_catalog(
            scope=scope,
            read_scope=read_scope,
            read_owner_key=read_owner_key,
            read_catalog=read_catalog,
            read_expected_fingerprint=read_expected_fingerprint,
            clock=clock,
            excluded_keys=excluded_keys,
        )
        items = tuple(read(p) for p in sorted(PURPOSES))
        if any(item.catalog_fingerprint != fingerprint for item in items):
            raise _deny()
        plan = NativeSourceGenerationPlan(
            scope,
            fingerprint,
            source_identity_mounts(scope, fingerprint),
            tuple(
                (item.purpose, source_identity_writer_mount(scope, item.purpose, fingerprint))
                for item in items
                if item.source is not None
            ),
            tuple(item.purpose for item in items if item.source is None),
        )
        if (
            tuple(read(p) for p in sorted(PURPOSES)) != items
            or read_expected_fingerprint() != fingerprint
            or read_scope() != scope
        ):
            raise _deny()
        return plan
    except Exception:
        raise _deny() from None
