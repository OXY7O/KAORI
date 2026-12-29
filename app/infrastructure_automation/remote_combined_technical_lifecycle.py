"""Distinct exact combined technical local lifecycle observation.

Only an independently appointed native observer can attest capture/removal.
This verifies public proof; it neither creates a worker nor asserts SSH cessation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_controller import CombinedStagedAttempt
from app.infrastructure_automation.remote_runtime_measurement import _digest


def _deny() -> ValueError:
    return ValueError('Combined technical local lifecycle refused')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedLaunchReservation:
    task_id: str
    nonce: str


@dataclass(frozen=True, slots=True, repr=False)
class CombinedLifecycleObservation:
    phase: str
    reservation: CombinedLaunchReservation
    container_id: str
    worker_image_digest: str
    native_capture_ref: str
    offer_key: bytes
    observed_at: datetime
    expires_at: datetime
    signature: bytes


def _utc(value: datetime) -> bool:
    return type(value) is datetime and value.utcoffset() == timedelta(0)


def valid_reservation(value: CombinedLaunchReservation) -> bool:
    try:
        return (
            type(value) is CombinedLaunchReservation
            and str(UUID(value.task_id)) == value.task_id
            and _digest(value.nonce)
        )
    except (TypeError, ValueError, AttributeError):
        return False


def lifecycle_statement(
    binding: CombinedTechnicalResultBinding,
    attempt: CombinedStagedAttempt,
    observation: CombinedLifecycleObservation,
    *,
    observer_ref: str,
) -> bytes:
    if (
        type(observation) is not CombinedLifecycleObservation
        or not valid_reservation(observation.reservation)
        or observation.phase not in ('created', 'removed')
        or not _digest(observation.container_id)
        or not _digest(observation.native_capture_ref)
        or type(observation.worker_image_digest) is not str
        or not observation.worker_image_digest.startswith('sha256:')
        or not _digest(observation.worker_image_digest.removeprefix('sha256:'))
        or type(observation.offer_key) is not bytes
        or len(observation.offer_key) != 32
        or not _utc(observation.observed_at)
        or not _utc(observation.expires_at)
        or not observation.observed_at < observation.expires_at <= observation.observed_at + timedelta(seconds=60)
        or attempt.job_public_id != binding.job_public_id
        or not _digest(attempt.consumption_fingerprint)
        or not _digest(observer_ref)
    ):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_technical_local_lifecycle.v1',
            'binding': binding.statement(),
            'consumption_fingerprint': attempt.consumption_fingerprint,
            'observer_authority_ref': observer_ref,
            'phase': observation.phase,
            'task_id': observation.reservation.task_id,
            'launch_nonce': observation.reservation.nonce,
            'container_id': observation.container_id,
            'worker_image_digest': observation.worker_image_digest,
            'offer_key': observation.offer_key.hex(),
            'native_capture_ref': observation.native_capture_ref,
            'observed_at': observation.observed_at.isoformat(),
            'expires_at': observation.expires_at.isoformat(),
            'local_removed': observation.phase == 'removed',
            'remote_cessation_verified': False,
            'execution_authorized': False,
            'mutation_authorized': False,
        }
    )


def verify_lifecycle_observation(binding, attempt, observation, reservation, authority, *, phase, now, original=None):
    try:
        if (
            observation.phase != phase
            or observation.reservation != reservation
            or not attempt.consumed.consumed_at <= observation.observed_at <= now < observation.expires_at
            or (phase == 'created' and observation.expires_at > attempt.consumed.expires_at)
            or (
                phase == 'removed'
                and (
                    original is None
                    or (observation.container_id, observation.worker_image_digest, observation.offer_key)
                    != (original.container_id, original.worker_image_digest, original.offer_key)
                    or observation.observed_at < original.observed_at
                    or observation.native_capture_ref == original.native_capture_ref
                )
            )
        ):
            return False
        proof = lifecycle_statement(
            binding, attempt, observation, observer_ref=authority.evidence.observer_authority_ref
        )
        return verify_statement(
            proof,
            issued_at=observation.observed_at,
            expires_at=observation.expires_at,
            signature=observation.signature,
            verification_key=Ed25519PublicKey.from_public_bytes(authority.evidence.observer_key),
            now=now,
        )
    except Exception:
        return False
