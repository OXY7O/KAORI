"""Integrated source-only native witness producer for the combined operation.

The installation owner provides separately authenticated native purpose and
provider pins. The producer consumes exact signed provider observations
only, verifies the existing independently signed worker result, and signs
only the narrow witness schemas with purpose-specific custody ports. No
key issuance or export, generic signer, provider mutation, native route,
worker launch, execution admission or install is registered here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_result import verify_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_summary import qualify_combined_technical_summary
from app.infrastructure_automation.remote_combined_technical_witness_authority import (
    CLOCK_PURPOSE,
    PURPOSES,
    CombinedWitnessAppointment,
    qualify_combined_witness_appointment,
)
from app.infrastructure_automation.remote_combined_technical_witness_bundle import decode_combined_witness_bundle
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_technical_clock_witness import _windows
from app.infrastructure_automation.remote_technical_independent_witness import _dns, _network, _privilege
from app.infrastructure_automation.remote_technical_result_key import qualify_attempt_window
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalReview
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.portable_docker import PROJECT

INSTALL_SCHEMA = 'kaori.automation.combined_native_witness_installation.v1'
PROVIDER_SCHEMA = 'kaori.automation.combined_native_provider_observation.v1'
PROVIDER_START_SCHEMA = 'kaori.automation.combined_native_provider_observation_start.v1'
_REQUIRED_ROLES = {'appointment', 'dns-policy'} | {f'witness:{purpose}' for purpose in PURPOSES}
_ROLES = _REQUIRED_ROLES | {f'provider:{purpose}' for purpose in PURPOSES}
_SIG = re.compile(r'[a-f0-9]{128}')
_EE = re.compile(r'sha256:[a-f0-9]{64}')


@dataclass(frozen=True, slots=True, repr=False)
class NativeWitnessScope:
    project: str
    cluster: str
    source: str
    image: str
    connection_id: int
    source_review_fingerprint: str
    ee_digest: str


@dataclass(frozen=True, slots=True, repr=False)
class NativePublicPin:
    public_key: bytes
    authority_ref: str


@dataclass(frozen=True, slots=True, repr=False)
class NativeWitnessInstallation:
    scope: NativeWitnessScope
    fingerprint: str
    deployment_root: bytes
    pins: tuple[tuple[str, NativePublicPin], ...]
    issued_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class ProducedNativeWitnessBundle:
    appointment: CombinedWitnessAppointment
    bundle_wire: bytes
    summary: dict[str, object]


def _deny():
    return AutomationPilotDenied('Native technical witness production unavailable or unqualified')


def _scope_valid(scope):
    return (
        type(scope) is NativeWitnessScope
        and type(scope.project) is str
        and PROJECT.fullmatch(scope.project) is not None
        and str(UUID(scope.cluster)) == scope.cluster
        and type(scope.source) is str
        and re.fullmatch(r'[a-f0-9]{40}', scope.source) is not None
        and type(scope.image) is str
        and _EE.fullmatch(scope.image) is not None
        and type(scope.connection_id) is int
        and scope.connection_id > 0
        and _digest(scope.source_review_fingerprint)
        and type(scope.ee_digest) is str
        and _EE.fullmatch(scope.ee_digest) is not None
    )


def _pin_valid(pin):
    return (
        type(pin) is NativePublicPin
        and type(pin.public_key) is bytes
        and len(pin.public_key) == 32
        and _digest(pin.authority_ref)
    )


def _envelope(wire, limit):
    if type(wire) is not bytes or not 0 < len(wire) <= limit:
        raise _deny()
    envelope = json.loads(wire)
    if (
        type(envelope) is not dict
        or set(envelope) != {'payload', 'signature'}
        or canonical_statement(envelope) != wire
        or type(envelope['payload']) is not dict
        or type(envelope['signature']) is not str
        or _SIG.fullmatch(envelope['signature']) is None
    ):
        raise _deny()
    return envelope['payload'], bytes.fromhex(envelope['signature'])


def _valid_signature(payload, signature, key, now):
    return verify_statement(
        canonical_statement(payload),
        issued_at=_timestamp(payload['issued_at']),
        expires_at=_timestamp(payload['expires_at']),
        signature=signature,
        verification_key=Ed25519PublicKey.from_public_bytes(key),
        now=now,
    )


def qualify_native_witness_installation(
    wire: bytes,
    *,
    expected_fingerprint: str,
    deployment_root: bytes,
    scope: NativeWitnessScope,
    now: datetime,
    read_native_pin: Callable[[str], NativePublicPin | None],
    excluded_keys: tuple[bytes, ...],
) -> NativeWitnessInstallation:
    """Qualify an independently approved exact deployment and its native role metadata.

    The installer must supply current authenticated native metadata from the
    independent purpose and provider authorities, not the signed manifest alone.
    """
    try:
        if (
            not _scope_valid(scope)
            or not _digest(expected_fingerprint)
            or type(wire) is not bytes
            or sha256(wire).hexdigest() != expected_fingerprint
            or type(deployment_root) is not bytes
            or len(deployment_root) != 32
            or type(excluded_keys) is not tuple
            or any(type(k) is not bytes or len(k) != 32 for k in excluded_keys)
            or deployment_root in excluded_keys
        ):
            raise _deny()
        manifest, signature = _envelope(wire, 16384)
        if (
            set(manifest)
            != {
                'schema',
                'purpose',
                'scope',
                'pins',
                'issued_at',
                'expires_at',
                'execution_authorized',
                'mutation_authorized',
            }
            or manifest['schema'] != INSTALL_SCHEMA
            or manifest['purpose'] != 'combined_native_witness_installation'
            or canonical_statement({'scope': manifest['scope']}) != canonical_statement({'scope': asdict(scope)})
            or manifest['execution_authorized'] is not False
            or manifest['mutation_authorized'] is not False
            or type(manifest['pins']) is not dict
            or not _REQUIRED_ROLES <= set(manifest['pins']) <= _ROLES
            or not _valid_signature(manifest, signature, deployment_root, now)
        ):
            raise _deny()
        keys = {*excluded_keys, deployment_root}
        refs = set()
        pins = []
        for role, row in sorted(manifest['pins'].items()):
            if type(row) is not dict or set(row) != {'public_key', 'authority_ref'} or not _digest(row['public_key']):
                raise _deny()
            pin = NativePublicPin(bytes.fromhex(row['public_key']), row['authority_ref'])
            if (
                not _pin_valid(pin)
                or pin.public_key in keys
                or pin.authority_ref in refs
                or read_native_pin(role) != pin
            ):
                raise _deny()
            keys.add(pin.public_key)
            refs.add(pin.authority_ref)
            pins.append((role, pin))
        absent = _ROLES - set(manifest['pins'])
        if (
            any(read_native_pin(role) is not None for role in absent)
            or any(read_native_pin(role) != pin for role, pin in pins)
            or any(read_native_pin(role) is not None for role in absent)
        ):
            raise _deny()
        return NativeWitnessInstallation(
            scope,
            expected_fingerprint,
            deployment_root,
            tuple(pins),
            _timestamp(manifest['issued_at']),
            _timestamp(manifest['expires_at']),
        )
    except Exception:
        raise _deny() from None


def _current(installation, binding, now, read_current, excluded_keys):
    if (
        type(installation) is not NativeWitnessInstallation
        or not _scope_valid(installation.scope)
        or type(binding) is not CombinedTechnicalResultBinding
        or read_current() != installation
        or not installation.issued_at <= now < installation.expires_at
        or (binding.connection_id, binding.source_review_fingerprint, binding.ee_digest)
        != (
            installation.scope.connection_id,
            installation.scope.source_review_fingerprint,
            installation.scope.ee_digest,
        )
    ):
        raise _deny()
    binding.statement()
    pins = dict(installation.pins)
    if (
        not _REQUIRED_ROLES <= set(pins) <= _ROLES
        or len(installation.pins) != len(pins)
        or any(not _pin_valid(p) for p in pins.values())
    ):
        raise _deny()
    keys = {p.public_key for p in pins.values()}
    if (
        len(keys) != len(pins)
        or len({p.authority_ref for p in pins.values()}) != len(pins)
        or (keys | {installation.deployment_root}) & set(excluded_keys)
        or installation.deployment_root in keys
    ):
        raise _deny()
    return pins


def _sign(payload, sign, key, now):
    signature = sign(canonical_statement(payload))
    if type(signature) is not bytes or len(signature) != 64 or not _valid_signature(payload, signature, key, now):
        raise _deny()
    return canonical_statement({'payload': payload, 'signature': signature.hex()})


def prepare_native_witness_appointment(
    *,
    installation: NativeWitnessInstallation,
    binding: CombinedTechnicalResultBinding,
    not_before: datetime,
    not_after: datetime,
    clock: Callable[[], datetime],
    read_current: Callable[[], NativeWitnessInstallation | None],
    sign_appointment: Callable[[bytes], bytes],
    excluded_keys: tuple[bytes, ...],
) -> CombinedWitnessAppointment:
    """Issue the exact appointment before independent observation collection."""
    try:
        now = clock()
        qualify_attempt_window(not_before, not_after, now)
        pins = _current(installation, binding, now, read_current, excluded_keys)
        expiry = min(not_after, installation.expires_at)
        payload = {
            'schema': 'kaori.automation.combined_technical_observer_appointment.v1',
            'purpose': 'combined_technical_observer_appointment',
            'binding': binding.statement(),
            'pins': {
                p: {
                    'public_key': pins['witness:' + p].public_key.hex(),
                    'authority_ref': pins['witness:' + p].authority_ref,
                }
                for p in PURPOSES
            },
            'issued_at': now.isoformat(),
            'expires_at': expiry.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
        root = pins['appointment'].public_key
        wire = _sign(payload, sign_appointment, root, now)
        current = clock()
        _current(installation, binding, current, read_current, excluded_keys)
        appointment = CombinedWitnessAppointment(wire, sha256(wire).hexdigest(), root)
        qualify_combined_witness_appointment(
            appointment,
            binding=binding,
            not_before=not_before,
            not_after=not_after,
            now=current,
            excluded_keys=excluded_keys,
        )
        return appointment
    except Exception:
        raise _deny() from None


def qualify_native_provider_start(
    wire, purpose, pin, *, binding, context, targets, appointment, appointment_fingerprint, now
):
    payload, signature = _envelope(wire, 8192)
    if (
        set(payload)
        != {
            'schema',
            'purpose',
            'binding',
            'context_fingerprint',
            'appointment_fingerprint',
            'provider_authority_ref',
            'native_capture_ref',
            'source_fingerprint',
            'issued_at',
            'expires_at',
            'execution_authorized',
            'mutation_authorized',
        }
        or payload['schema'] != PROVIDER_START_SCHEMA
        or payload['purpose'] != purpose
        or canonical_statement({'binding': payload['binding']}) != canonical_statement({'binding': binding.statement()})
        or payload['context_fingerprint'] != context.fingerprint(targets)
        or payload['appointment_fingerprint'] != appointment_fingerprint
        or payload['provider_authority_ref'] != pin.authority_ref
        or not _digest(payload['native_capture_ref'])
        or not _digest(payload['source_fingerprint'])
        or payload['execution_authorized'] is not False
        or payload['mutation_authorized'] is not False
        or not appointment.issued_at
        <= _timestamp(payload['issued_at'])
        <= now
        < _timestamp(payload['expires_at'])
        <= appointment.expires_at
        or not _valid_signature(payload, signature, pin.public_key, now)
    ):
        raise _deny()
    return payload


def _provider_observations(
    wire, purpose, pin, *, binding, context, targets, review, result, appointment, appointment_fingerprint, now
):
    payload, signature = _envelope(wire, 32768)
    if (
        set(payload)
        != {
            'schema',
            'purpose',
            'binding',
            'context_fingerprint',
            'result_fingerprint',
            'appointment_fingerprint',
            'start_receipt',
            'provider_authority_ref',
            'issued_at',
            'expires_at',
            'observations',
        }
        or payload['schema'] != PROVIDER_SCHEMA
        or payload['purpose'] != purpose
        or canonical_statement({'binding': payload['binding']}) != canonical_statement({'binding': binding.statement()})
        or payload['context_fingerprint'] != context.fingerprint(targets)
        or payload['result_fingerprint'] != result
        or payload['appointment_fingerprint'] != appointment_fingerprint
        or payload['provider_authority_ref'] != pin.authority_ref
        or not appointment.issued_at
        <= _timestamp(payload['issued_at'])
        <= now
        < _timestamp(payload['expires_at'])
        <= appointment.expires_at
        or not _valid_signature(payload, signature, pin.public_key, now)
    ):
        raise _deny()
    start_hex = payload['start_receipt']
    if type(start_hex) is not str or not 0 < len(start_hex) <= 16384 or re.fullmatch(r'[a-f0-9]+', start_hex) is None:
        raise _deny()
    start = qualify_native_provider_start(
        bytes.fromhex(start_hex),
        purpose,
        pin,
        binding=binding,
        context=context,
        targets=targets,
        appointment=appointment,
        appointment_fingerprint=appointment_fingerprint,
        now=now,
    )
    if (
        not _timestamp(start['issued_at'])
        <= _timestamp(payload['issued_at'])
        < _timestamp(payload['expires_at'])
        <= _timestamp(start['expires_at'])
    ):
        raise _deny()
    rows = payload['observations']
    if purpose == CLOCK_PURPOSE:
        if (
            type(rows) is not dict
            or set(rows) != {'reference_synchronized', 'windows'}
            or rows['reference_synchronized'] is not True
        ):
            raise _deny()
        _windows(
            rows['windows'],
            targets,
            not_before=_timestamp(start['issued_at']),
            issued_at=_timestamp(payload['issued_at']),
        )
    else:
        if type(rows) is not list or not 1 <= len(rows) <= 24:
            raise _deny()
        if purpose == 'dns_resolution':
            _dns(rows, context)
        elif purpose == 'network_path_policy':
            _network(rows, context)
        elif purpose == 'privileged_identity':
            _privilege(rows, review)
        else:
            raise _deny()
    return payload


def produce_native_witness_bundle(
    *,
    installation,
    appointment,
    context,
    binding,
    targets,
    result_wire,
    root_key,
    receipt_wire,
    not_before,
    not_after,
    clock,
    read_current,
    read_provider,
    sign_witness,
    excluded_keys,
) -> ProducedNativeWitnessBundle | None:
    """Verify all available source receipts first; never sign a caller-selected witness.

    A missing source remains Unknown; malformed or changed evidence refuses the
    bundle. No retries or partial publication. Signers are fixed-purpose native
    custody ports, not a generic user-facing endpoint.
    """
    try:
        now = clock()
        if context.fingerprint(targets) != binding.target_review_fingerprint:
            raise _deny()
        result = verify_combined_technical_handoff(
            result_wire,
            binding=binding,
            targets=targets,
            root_key=root_key,
            receipt_wire=receipt_wire,
            not_before=not_before,
            not_after=not_after,
            now=now,
        )
        receipt = verify_combined_technical_key_receipt(
            receipt_wire, binding=binding, root_key=root_key, not_before=not_before, not_after=not_after, now=now
        )
        excluded = tuple(set((*excluded_keys, root_key.public_bytes_raw(), receipt.result_key)))
        pins = _current(installation, binding, now, read_current, excluded)
        if appointment.root_public_key != pins['appointment'].public_key:
            raise _deny()
        appointed = qualify_combined_witness_appointment(
            appointment, binding=binding, not_before=not_before, not_after=not_after, now=now, excluded_keys=excluded
        )
        if appointed.expires_at > installation.expires_at or any(
            (appointed.pins[p].public_key, appointed.pins[p].authority_ref)
            != (pins['witness:' + p].public_key, pins['witness:' + p].authority_ref)
            for p in PURPOSES
        ):
            raise _deny()
        review = RemoteTechnicalReview(tuple(item.technical for item in result.review.hosts))
        raw = {p: read_provider(p) for p in sorted(PURPOSES)}
        qualified = {
            p: _provider_observations(
                w,
                p,
                pins['provider:' + p],
                binding=binding,
                context=context,
                targets=targets,
                review=review,
                result=result.fingerprint,
                appointment=appointed,
                appointment_fingerprint=appointment.expected_fingerprint,
                now=now,
            )
            for p, w in raw.items()
            if w is not None
        }

        def still_current():
            latest = clock()
            _current(installation, binding, latest, read_current, excluded)
            if not appointed.issued_at <= latest < appointed.expires_at or any(
                read_provider(p) != w for p, w in raw.items()
            ):
                raise _deny()
            return latest

        still_current()
        if not qualified:
            return None
        witnesses = {}
        clock_wire = None
        for purpose, source in sorted(qualified.items()):
            current = still_current()
            expires = min(_timestamp(source['expires_at']), appointed.expires_at)
            if current >= expires:
                raise _deny()
            pin = pins['witness:' + purpose]
            common = {
                'purpose': purpose,
                'binding': binding.statement(),
                'result_fingerprint': result.fingerprint,
                'issued_at': current.isoformat(),
                'expires_at': expires.isoformat(),
            }
            if purpose == CLOCK_PURPOSE:
                payload = {
                    'schema': 'kaori.automation.combined_technical_clock_reference.v1',
                    **common,
                    'reference_authority_ref': pin.authority_ref,
                    **source['observations'],
                }
            else:
                payload = {
                    'schema': 'kaori.automation.combined_technical_independent_witness.v1',
                    **common,
                    'context_fingerprint': context.fingerprint(targets),
                    'authority_ref': pin.authority_ref,
                    'observations': source['observations'],
                }
            signed = _sign(payload, lambda statement: sign_witness(purpose, statement), pin.public_key, current)
            if purpose == CLOCK_PURPOSE:
                clock_wire = signed.hex()
            else:
                witnesses[purpose] = signed.hex()
        current = still_current()
        bundle = canonical_statement(
            {
                'schema': 'kaori.automation.combined_technical_witness_bundle.v1',
                'binding': binding.statement(),
                'result_fingerprint': result.fingerprint,
                'appointment_fingerprint': appointment.expected_fingerprint,
                'witnesses': witnesses,
                'clock': clock_wire,
            }
        )
        decoded = decode_combined_witness_bundle(
            bundle,
            appointment=appointment,
            binding=binding,
            result_fingerprint=result.fingerprint,
            not_before=not_before,
            not_after=not_after,
            now=current,
            excluded_keys=excluded,
        )
        summary = qualify_combined_technical_summary(
            result_wire,
            context=context,
            binding=binding,
            targets=targets,
            root_key=root_key,
            receipt_wire=receipt_wire,
            not_before=not_before,
            not_after=not_after,
            now=current,
            witness_appointment=appointment,
            independent_witnesses=decoded.witnesses,
            clock_reference_wire=decoded.clock_reference_wire,
            clock_observer_key=decoded.clock_observer_key,
            clock_reference_authority_ref=decoded.clock_reference_authority_ref,
            excluded_observer_keys=excluded,
        )
        if summary['full_preflight_verified'] is not False or summary['execution_authorized'] is not False:
            raise _deny()
        return ProducedNativeWitnessBundle(appointment, bundle, summary)
    except Exception:
        raise _deny() from None
