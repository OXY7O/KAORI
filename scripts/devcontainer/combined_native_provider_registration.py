"""Exact deployment-owner signed provider registration, no live provider registration.

Every purpose is explicitly registered or unavailable. Actual native source
identity and pin are independently read back, never inferred from a worker
fact or an application's credential. Missing sources receive no fake key.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_witness_producer import (
    NativePublicPin,
    NativeWitnessInstallation,
    _envelope,
    _pin_valid,
    _valid_signature,
)

REGISTRY_SCHEMA = 'kaori.automation.combined_native_provider_registration.v1'


def _deny():
    return AutomationPilotDenied('Native provider registration unavailable or unqualified')


@dataclass(frozen=True, slots=True, repr=False)
class NativeProviderRegistration:
    installation_fingerprint: str
    purpose: str
    pin: NativePublicPin
    source_fingerprint: str


@dataclass(frozen=True, slots=True, repr=False)
class NativeProviderRegistry:
    wire: bytes
    fingerprint: str
    installation_fingerprint: str
    registrations: tuple[NativeProviderRegistration, ...]
    unavailable: tuple[str, ...]
    issued_at: datetime
    expires_at: datetime


def qualify_native_provider_registry(
    wire, *, expected_fingerprint, installation, read_current, clock, read_source_registration
):
    """Owner verifies signed manifest and separately authenticated source readback."""
    try:
        now = clock()
        if (
            type(installation) is not NativeWitnessInstallation
            or read_current() != installation
            or not installation.issued_at <= now < installation.expires_at
            or not _digest(expected_fingerprint)
            or type(wire) is not bytes
            or sha256(wire).hexdigest() != expected_fingerprint
        ):
            raise _deny()
        body, sig = _envelope(wire, 16384)
        if (
            set(body)
            != {
                'schema',
                'purpose',
                'scope',
                'installation_fingerprint',
                'sources',
                'issued_at',
                'expires_at',
                'execution_authorized',
                'mutation_authorized',
            }
            or body['schema'] != REGISTRY_SCHEMA
            or body['purpose'] != 'combined_native_provider_registration'
            or canonical_statement({'scope': body['scope']})
            != canonical_statement({'scope': asdict(installation.scope)})
            or body['installation_fingerprint'] != installation.fingerprint
            or type(body['sources']) is not dict
            or set(body['sources']) != PURPOSES
            or body['execution_authorized'] is not False
            or body['mutation_authorized'] is not False
            or not installation.issued_at
            <= _timestamp(body['issued_at'])
            <= now
            < _timestamp(body['expires_at'])
            <= installation.expires_at
            or not _valid_signature(body, sig, installation.deployment_root, now)
        ):
            raise _deny()
        pins = dict(installation.pins)
        registered = []
        unavailable = []
        for purpose, row in sorted(body['sources'].items()):
            if type(row) is not dict:
                raise _deny()
            if row == {'state': 'unavailable'}:
                if read_source_registration(purpose) is not None:
                    raise _deny()
                unavailable.append(purpose)
                continue
            if (
                set(row) != {'state', 'public_key', 'provider_authority_ref', 'source_fingerprint'}
                or row['state'] != 'registered'
                or not _digest(row['public_key'])
                or not _digest(row['provider_authority_ref'])
                or not _digest(row['source_fingerprint'])
            ):
                raise _deny()
            pin = NativePublicPin(bytes.fromhex(row['public_key']), row['provider_authority_ref'])
            if not _pin_valid(pin) or pins.get('provider:' + purpose) != pin:
                raise _deny()
            item = NativeProviderRegistration(installation.fingerprint, purpose, pin, row['source_fingerprint'])
            if read_source_registration(purpose) != item:
                raise _deny()
            registered.append(item)
        expected = {item.purpose: item for item in registered}
        if (
            any(read_source_registration(p) != expected.get(p) for p in sorted(PURPOSES))
            or read_current() != installation
            or not _timestamp(body['issued_at']) <= clock() < _timestamp(body['expires_at'])
        ):
            raise _deny()
        return NativeProviderRegistry(
            wire,
            expected_fingerprint,
            installation.fingerprint,
            tuple(registered),
            tuple(unavailable),
            _timestamp(body['issued_at']),
            _timestamp(body['expires_at']),
        )
    except Exception:
        raise _deny() from None


def current_native_provider_registry(registry, installation, *, read_registry, read_installation, clock):
    """Verify immutable signed identity again on each protected native read.

    read_registry is the separate deployment owner that must independently
    requalify live source registrations; the local view rechecks signature
    and exact typed projection rather than trusting an arbitrary dataclass.
    """
    try:
        if type(registry) is not NativeProviderRegistry or read_registry() != registry:
            raise _deny()
        rows = {r.purpose: r for r in registry.registrations}
        qualified = qualify_native_provider_registry(
            registry.wire,
            expected_fingerprint=registry.fingerprint,
            installation=installation,
            read_current=read_installation,
            clock=clock,
            read_source_registration=rows.get,
        )
        if qualified != registry or read_registry() != registry:
            raise _deny()
        return qualified
    except Exception:
        raise _deny() from None
