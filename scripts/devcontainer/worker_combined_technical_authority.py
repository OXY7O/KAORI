"""Resolve v4 worker public authority from independent installed native pins.

Existing appointed observer/reviewer, installed admission/transition purpose
roots and runtime result root remain distinct. No signer, writer, provider
request, new grant or native appointment is registered by this module.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_dns_policy import (
    _DNS_FIELDS,
    decode_combined_dns_correlation,
    encode_combined_dns_correlation,
)
from app.infrastructure_automation.remote_combined_technical_admission import (
    CombinedAttemptEvidence,
    verify_combined_attempt_admission,
)
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedStagedAttempt,
    _record,
)
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    valid_reservation,
)
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)
from app.infrastructure_automation.remote_combined_technical_transport import (
    _attempt,
    _binding,
    _bytes,
    _data,
    _fields,
    _obj,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.security.authority_files import read_authority_file
from scripts.devcontainer.runtime_authority_install import RuntimeAuthorityPins
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, appointment_fingerprint
from scripts.devcontainer.worker_combined_technical_launch import AUTHORITY_MOUNT, observer_authority_ref

_ROOT_DIR = Path('/run/kaori/automation-worker-authority')
_PUBLIC_DIR = Path(AUTHORITY_MOUNT)
_ROOTS = ('runtime-admission-root.pub', 'transition-root.pub', 'runtime-root.pub')
_INPUTS = ('authority.json', 'measurement.json', 'intent.json')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedNativePinset:
    observer_key: bytes
    maker_key: bytes
    checker_key: bytes
    reviewer_key: bytes
    result_root_key: bytes
    observer_ref: str
    maker_ref: str
    checker_ref: str
    reviewer_ref: str
    result_root_ref: str


@dataclass(frozen=True, slots=True, repr=False)
class MountedCombinedAuthority:
    authority: CombinedControllerAuthority
    binding: CombinedTechnicalResultBinding
    targets: tuple[RemoteFactsTarget, ...]
    attempt: CombinedStagedAttempt
    reservation: CombinedLaunchReservation


def _deny() -> ValueError:
    return ValueError('Combined native public authority unavailable')


def _pin_ref(p: PrincipalAppointment, pins: RuntimeAuthorityPins, purpose: str, key: bytes, identity: str) -> str:
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_native_purpose_pin.v1',
                'appointment': appointment_fingerprint(p),
                'runtime_install_intake': pins.intake_sha256,
                'runtime_install_handoff': pins.handoff_sha256,
                'purpose': purpose,
                'identity_ref': identity,
                'key_sha256': sha256(key).hexdigest(),
                'operation': 'linux.remote_preflight.technical.v4',
                'source_revision': TECHNICAL_CANDIDATE_SHA,
            }
        )
    ).hexdigest()


def qualify_combined_native_pins(
    p: PrincipalAppointment, pins: RuntimeAuthorityPins, roots: tuple[bytes, bytes, bytes]
) -> CombinedNativePinset | None:
    """Pin purposes to canonical installed read-only public root readbacks.

    The native admission and transition purpose keys authenticate the two
    distinct decision statements for this operation, not the automated
    reviewer. Actual signing must still be performed by each protected native
    role and independently verify exact current request/operation.
    """
    try:
        if (
            type(pins) is not RuntimeAuthorityPins
            or (pins.project, pins.cluster, pins.source) != (p.project, p.cluster, p.source_revision)
            or type(roots) is not tuple
            or len(roots) != 3
            or any(type(key) is not bytes or len(key) != 32 for key in roots)
            or roots != (pins.admission_root, pins.transition_root, p.runtime_root)
            or len(
                {
                    pins.admission_root,
                    pins.transition_root,
                    p.runtime_root,
                    p.review_root,
                    p.reviewer_key,
                    p.observer_key,
                    p.provenance_key,
                }
            )
            != 7
            or len(
                {pins.admission_identity, pins.transition_identity, p.review_identity_ref, p.measurement_identity_ref}
            )
            != 4
            or not all(
                _digest(v)
                for v in (pins.intake_sha256, pins.handoff_sha256, pins.admission_identity, pins.transition_identity)
            )
        ):
            return None
        pset = CombinedNativePinset(
            p.observer_key,
            pins.admission_root,
            pins.transition_root,
            p.reviewer_key,
            p.runtime_root,
            observer_authority_ref(p),
            _pin_ref(p, pins, 'admission-decision', pins.admission_root, pins.admission_identity),
            _pin_ref(p, pins, 'transition-decision', pins.transition_root, pins.transition_identity),
            _pin_ref(p, pins, 'automated-reviewer', p.reviewer_key, appointment_fingerprint(p)),
            _pin_ref(p, pins, 'result-key', p.runtime_root, p.measurement_identity_ref),
        )
        return pset
    except Exception:
        return None


def combined_authority_files(value: MountedCombinedAuthority) -> tuple[bytes, bytes, bytes]:
    """Public signed evidence only; writer admission/mount preparation is external."""
    authority, evidence = value.authority, value.authority.evidence
    metadata = canonical_statement(
        {
            'schema': 'kaori.automation.combined_mounted_authority.v1',
            'binding': _data(value.binding),
            'targets': [_data(t) for t in value.targets],
            'attempt': _data(value.attempt),
            'reservation': asdict(value.reservation),
            'checker_id': evidence.checker_id,
            'authority_not_after': evidence.authority_not_after.isoformat(),
            'maker_signature': evidence.maker_signature.hex(),
            'checker_signature': evidence.checker_signature.hex(),
            'measurement_sha256': sha256(evidence.measurement_wire).hexdigest(),
            'intent_sha256': sha256(evidence.intent_wire).hexdigest(),
            **encode_combined_dns_correlation(authority.dns_policy_ref, authority.dns_requirements, value.targets),
        }
    )
    return metadata, evidence.measurement_wire, evidence.intent_wire


def decode_mounted_combined_authority(
    metadata: bytes,
    measurement: bytes,
    intent: bytes,
    *,
    p: PrincipalAppointment,
    runtime_pins: RuntimeAuthorityPins,
    roots: tuple[bytes, bytes, bytes],
    reservation: CombinedLaunchReservation,
    now: datetime,
) -> MountedCombinedAuthority | None:
    try:
        pins = qualify_combined_native_pins(p, runtime_pins, roots)
        if pins is None or not valid_reservation(reservation):
            return None
        row = _obj(
            metadata,
            {
                'binding',
                'targets',
                'attempt',
                'reservation',
                'checker_id',
                'authority_not_after',
                'maker_signature',
                'checker_signature',
                'measurement_sha256',
                'intent_sha256',
            },
            limit=16384,
            schema='kaori.automation.combined_mounted_authority.v1',
            optional_keys=_DNS_FIELDS,
        )
        binding = _binding(row['binding'])
        targets = tuple(RemoteFactsTarget(**_fields(t, RemoteFactsTarget)) for t in row['targets'])
        attempt = _attempt(row['attempt'])
        if (
            row['reservation'] != asdict(reservation)
            or binding.connection_id != p.connection_id
            or type(measurement) is not bytes
            or not 0 < len(measurement) <= 16384
            or type(intent) is not bytes
            or not 0 < len(intent) <= 16384
            or row['measurement_sha256'] != sha256(measurement).hexdigest()
            or row['intent_sha256'] != sha256(intent).hexdigest()
            or attempt.job_public_id != binding.job_public_id
            or attempt.execution_authorized is not False
            or attempt.mutation_authorized is not False
            or type(attempt.consumed.use_limit) is not int
            or attempt.consumed.execution_authorized is not False
            or attempt.consumed.mutation_authorized is not False
            or not attempt.consumed.consumed_at <= now < attempt.consumed.expires_at
        ):
            return None
        evidence = CombinedAttemptEvidence(
            pins.observer_key,
            pins.maker_key,
            pins.checker_key,
            pins.observer_ref,
            pins.maker_ref,
            pins.checker_ref,
            row['checker_id'],
            _timestamp(row['authority_not_after']),
            measurement,
            intent,
            _bytes(row['maker_signature'], length=64),
            _bytes(row['checker_signature'], length=64),
        )
        profile, policy = combined_technical_source_policy_blobs()
        source = CombinedTechnicalSourceReview(
            TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
        )
        dns_ref, dns_requirements = decode_combined_dns_correlation(row, targets)
        authority = CombinedControllerAuthority(
            source,
            evidence,
            pins.result_root_key,
            pins.result_root_ref,
            pins.reviewer_key,
            pins.reviewer_ref,
            dns_policy_ref=dns_ref,
            dns_requirements=dns_requirements,
        )
        consumed = verify_combined_attempt_admission(
            binding=binding, targets=targets, evidence=evidence, consumed_at=attempt.consumed.consumed_at
        )
        if (
            consumed != attempt.consumed
            or payload_fingerprint(_record(binding, consumed, authority)) != attempt.consumption_fingerprint
        ):
            return None
        value = MountedCombinedAuthority(authority, binding, targets, attempt, reservation)
        return value if combined_authority_files(value) == (metadata, measurement, intent) else None
    except Exception:
        return None


def read_mounted_combined_authority(
    p: PrincipalAppointment,
    runtime_pins: RuntimeAuthorityPins,
    *,
    reservation: CombinedLaunchReservation,
    now: datetime,
) -> MountedCombinedAuthority | None:
    """Use only fixed bounded root-owned read-only public files; re-read exact bytes."""
    try:
        roots = tuple(read_authority_file(_ROOT_DIR, name) for name in _ROOTS)
        files = tuple(read_authority_file(_PUBLIC_DIR, name) for name in _INPUTS)
        if any(raw is None for raw in (*roots, *files)):
            return None
        parsed_roots = tuple(bytes.fromhex(raw.decode('ascii').strip()) for raw in roots)
        if any(not _digest(raw.decode('ascii').strip()) for raw in roots):
            return None
        value = decode_mounted_combined_authority(
            *files, p=p, runtime_pins=runtime_pins, roots=parsed_roots, reservation=reservation, now=now
        )
        if (
            value is None
            or tuple(read_authority_file(_ROOT_DIR, name) for name in _ROOTS) != roots
            or tuple(read_authority_file(_PUBLIC_DIR, name) for name in _INPUTS) != files
        ):
            return None
        return value
    except Exception:
        return None
