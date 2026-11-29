"""Independent signed cessation claims, never Run acceptance (#5500)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.access.scope_policy import lock_explicit_permissions
from app.infrastructure_automation.kubernetes.run_recovery import (
    _lock_adopted_run,
    _uuid,
    review_current_recovery_hold,
)
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.integrations.secrets_management.secrets_pki.providers.credential_version_proof import (
    canonical_statement,
    verify_statement,
)
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.security.authority_files import read_authority_file

_AUTHORITY_DIR = Path('/run/kaori/automation-worker-authority')
_SCHEMA = 'kaori.kubespray.run_cessation_claim.v1'
_HEX = re.compile(r'[a-f0-9]{64}')
_SHA = re.compile(r'[a-f0-9]{40}')
_EE = re.compile(r'sha256:[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')
_PERMISSIONS = {'integrations.manage', 'inventory.view', 'jobs.execute'}


@dataclass(frozen=True, slots=True, repr=False)
class RunCessationClaim:
    fingerprint: str
    observed_at: datetime
    expires_at: datetime
    worker_stopped_verified: bool = False
    provisioning_verified: bool = False
    reservation_released: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _actor(value: object) -> bool:
    return type(value) is int and value > 0


def _digest(value: object) -> bool:
    return type(value) is str and _HEX.fullmatch(value) is not None


def _aware(value: object) -> bool:
    return isinstance(value, datetime) and value.utcoffset() is not None


def _time(value: object) -> datetime | None:
    if type(value) is not str or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.utcoffset() == timedelta(0) and parsed.isoformat() == value else None


def _selector(
    plan: JobExecution,
    run: JobExecution,
    fingerprint: str,
    *,
    reservation_id: str,
    actor_id: int,
) -> dict[str, Any] | None:
    # Caller supplies only canonical rows from the adopted-Run lock path.
    summary = plan.result_summary_json
    start, heartbeat = run.started_at, run.heartbeat_at
    task = run.celery_task_id
    if (
        not all(_uuid(value) for value in (reservation_id, plan.public_id, run.public_id))
        or not _actor(actor_id)
        or not _actor(run.requested_by_user_id)
        or actor_id == run.requested_by_user_id
        or run.status not in ('running', 'cancel_requested')
        or type(run.attempt_count) is not int
        or run.attempt_count != 1
        or start is None
        or not _aware(start)
        or heartbeat is None
        or not _aware(heartbeat)
        or heartbeat < start
        or type(task) is not str
        or not 1 <= len(task) <= 64
        or not _digest(fingerprint)
        or not _digest(run.parameter_fingerprint)
        or not isinstance(summary, dict)
        or not isinstance(summary.get('source_sha'), str)
        or _SHA.fullmatch(summary['source_sha']) is None
        or not isinstance(summary.get('execution_environment_digest'), str)
        or _EE.fullmatch(summary['execution_environment_digest']) is None
    ):
        return None
    return {
        'reservation_id': reservation_id,
        'plan_job_public_id': plan.public_id,
        'run_job_public_id': run.public_id,
        'plan_fingerprint': fingerprint,
        'parameter_fingerprint': run.parameter_fingerprint,
        'source_sha': summary['source_sha'],
        'execution_environment_digest': summary['execution_environment_digest'],
        'task_fingerprint': sha256(task.encode('utf-8')).hexdigest(),
        'attempt': 1,
        'started_at': start.astimezone(UTC).isoformat(),
        'last_heartbeat_at': heartbeat.astimezone(UTC).isoformat(),
        'run_status': run.status,
        'requested_by': run.requested_by_user_id,
        'observer_id': actor_id,
    }


def _read_claim_file(name: str) -> bytes | None:
    if name != 'cessation-root.pub' and re.fullmatch(r'cessation-[a-f0-9]{64}\.json', name) is None:
        return None
    return read_authority_file(_AUTHORITY_DIR, name)


def _verify_claim(selector: dict[str, Any], *, now: datetime) -> RunCessationClaim | None:
    name = 'cessation-' + sha256(canonical_statement(selector)).hexdigest() + '.json'
    pin, raw = _read_claim_file('cessation-root.pub'), _read_claim_file(name)
    if pin is None or raw is None or not _aware(now):
        return None
    try:
        key = pin.decode('ascii').strip()
        envelope = json.loads(raw)
        if not _digest(key) or not isinstance(envelope, dict) or set(envelope) != {'payload', 'signature'}:
            return None
        if canonical_statement(envelope) != raw.strip():
            return None
        payload, signature = envelope['payload'], envelope['signature']
        if not isinstance(payload, dict) or not isinstance(signature, str) or _SIGNATURE.fullmatch(signature) is None:
            return None
        if set(payload) != {
            'schema',
            'state',
            'selector',
            'issuer_id',
            'runtime_instance_ref',
            'dispatch_provenance_ref',
            'cessation_evidence_ref',
            'ceased_at',
            'observed_at',
            'issued_at',
            'expires_at',
        }:
            return None
        if (
            payload['schema'] != _SCHEMA
            or payload['state'] != 'cessation_claimed'
            or canonical_statement({'selector': payload['selector']}) != canonical_statement({'selector': selector})
            or not _actor(payload['issuer_id'])
            or payload['issuer_id'] in (selector['requested_by'], selector['observer_id'])
            or any(
                not _digest(payload[field])
                for field in (
                    'runtime_instance_ref',
                    'dispatch_provenance_ref',
                    'cessation_evidence_ref',
                )
            )
        ):
            return None
        heartbeat = _time(selector['last_heartbeat_at'])
        ceased, observed, issued, expires = (
            _time(payload[field]) for field in ('ceased_at', 'observed_at', 'issued_at', 'expires_at')
        )
        if (
            heartbeat is None
            or ceased is None
            or observed is None
            or issued is None
            or expires is None
            or not heartbeat <= ceased <= observed <= issued <= now < expires
            or now >= observed + timedelta(seconds=60)
            or not timedelta(0) < expires - issued <= timedelta(minutes=5)
            or not verify_statement(
                canonical_statement(payload),
                issued_at=issued,
                expires_at=expires,
                signature=bytes.fromhex(signature),
                verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)),
                now=now,
            )
        ):
            return None
        return RunCessationClaim(
            sha256(raw.strip()).hexdigest(), observed, min(expires, observed + timedelta(seconds=60))
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return None


def review_run_cessation_claim(*, reservation_id: str, actor_id: int) -> RunCessationClaim | None:
    """Read a signed assertion under caller-owned locks, not proof of worker cessation.

    Actual runtime-to-dispatch linkage, stopped remote descendants, independent
    external authority provisioning and admitted caller remain separate gates.
    No provider call, database write, commit, retry or target release.
    """
    if (
        not local_security_review_enabled()
        or not _uuid(reservation_id)
        or not _actor(actor_id)
        or not lock_explicit_permissions(actor_id, _PERMISSIONS)
    ):
        return None
    plan, run, fingerprint = _lock_adopted_run(reservation_id, actor_id)
    selector = _selector(plan, run, fingerprint, reservation_id=reservation_id, actor_id=actor_id)
    if selector is None:
        return None
    claim = _verify_claim(selector, now=datetime.now(UTC))
    if claim is None:
        return None
    final = _verify_claim(selector, now=datetime.now(UTC))
    return claim if final == claim else None


@dataclass(frozen=True, slots=True, repr=False)
class HeldRunCessationReview:
    hold_fingerprint: str
    claim_fingerprint: str
    observed_at: datetime
    expires_at: datetime
    worker_stopped_verified: bool = False
    provisioning_verified: bool = False
    reservation_released: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


def review_held_run_cessation_claim(*, reservation_id: str, owner_id: int) -> HeldRunCessationReview | None:
    """Correlate a fresh signed assertion to a current canonical recovery hold.

    Caller owns authenticated selection and transaction cleanup. Neither
    record proves actual worker or remote descendant cessation.
    """
    hold = review_current_recovery_hold(reservation_id=reservation_id, owner_id=owner_id)
    recorded_at = _time(hold.get('recorded_at'))
    if recorded_at is None:
        return None
    claim = review_run_cessation_claim(reservation_id=reservation_id, actor_id=owner_id)
    if claim is None or claim.observed_at < recorded_at:
        return None
    final_hold = review_current_recovery_hold(reservation_id=reservation_id, owner_id=owner_id)
    fingerprint = payload_fingerprint(hold)
    if payload_fingerprint(final_hold) != fingerprint:
        return None
    final_claim = review_run_cessation_claim(reservation_id=reservation_id, actor_id=owner_id)
    if final_claim != claim or datetime.now(UTC) >= claim.expires_at:
        return None
    return HeldRunCessationReview(fingerprint, claim.fingerprint, claim.observed_at, claim.expires_at)
