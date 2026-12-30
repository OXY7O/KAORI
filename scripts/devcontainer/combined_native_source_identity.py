"""Installer-only readback of an independently admitted native source identity.

An authenticated owner read port independently resolves the exact source
expectation and the current native pin. An existing source adapter can
supply a narrow signed public identity receipt. This module reads it from a
fixed protected mount and returns the canonical installation intent port.
No source is provisioned, signed, registered, mounted or activated here.
"""

from __future__ import annotations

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
from scripts.devcontainer.combined_native_installation_package import NativeProviderSource
from scripts.devcontainer.combined_native_witness_producer import (
    NativeWitnessScope,
    _envelope,
    _pin_valid,
    _scope_valid,
    _valid_signature,
)
from scripts.devcontainer.portable_docker import VOLUME, private_subpath

SCHEMA = 'kaori.automation.combined_native_provider_source_identity.v1'
FILE = 'source-identity.json'
IDENTITY_PATHS = {purpose: Path('/run/kaori/combined-native-source-identity') / purpose for purpose in sorted(PURPOSES)}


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


def _deny():
    return AutomationPilotDenied('Independent native provider source identity unavailable or unqualified')


def _subpath(scope, purpose):
    if not _scope_valid(scope) or purpose not in PURPOSES:
        raise _deny()
    generation = sha256(canonical_statement(asdict(scope))).hexdigest()
    return private_subpath(scope.project, f'combined-independent-witness/source-identity/{generation}/{purpose}')


def source_identity_mounts(scope):
    """Protected installer reads only; no worker or application mount."""
    return tuple(
        f'type=volume,source={VOLUME},volume-subpath={_subpath(scope, purpose)},volume-nocopy,target={path},readonly'
        for purpose, path in sorted(IDENTITY_PATHS.items())
    )


def _require_mount(scope, purpose):
    target = IDENTITY_PATHS[purpose]
    suffix = '/volumes/' + VOLUME + '/_data/' + _subpath(scope, purpose)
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
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or not os.statvfs(target).f_flag & os.ST_RDONLY
    ):
        raise _deny()


def _qualified_expectation(expectation, scope, purpose, excluded_keys):
    if (
        type(expectation) is not NativeProviderExpectation
        or expectation.scope != scope
        or expectation.purpose != purpose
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


def _qualify_wire(wire, scope, source, now):
    payload, signature = _envelope(wire, 16384)
    if (
        set(payload)
        != {
            'schema',
            'scope',
            'purpose',
            'source_fingerprint',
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
            expected_files = [FILE] if source else []
            _require_mount(scope, purpose)
            if sorted(os.listdir(target)) != expected_files:
                raise _deny()
            wire = None
            if source is not None:
                wire = read_authority_file(target, FILE)
                _qualify_wire(wire, scope, source, clock())
            _require_mount(scope, purpose)
            if (
                sorted(os.listdir(target)) != expected_files
                or (source is not None and read_authority_file(target, FILE) != wire)
                or read_expectation(purpose) != expectation
                or read_native_pin('provider:' + purpose) != expected_pin
                or read_scope() != scope
            ):
                raise _deny()
            if source is not None:
                _qualify_wire(wire, scope, source, clock())
            _require_mount(scope, purpose)
            return source
        except Exception:
            raise _deny() from None

    return read
