"""Independently signed EE measurement evidence, not runtime admission (#5471).

The deployment authority measures the worker outside KAORI. This reader
authenticates a bounded claim; it does not measure OCI runtime identity,
accept the disabled upstream source or authorize credential access/SSH.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any, TypedDict

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import (
    canonical_statement,
    verify_statement,
)
from app.infrastructure_automation.kubernetes.source_policy import (
    ANSIBLE_CORE_VERSION,
    ANSIBLE_RUNNER_VERSION,
    SOURCE_CANDIDATE_SHA,
)
from app.infrastructure_automation.remote_activation_request import (
    review_current_activation_snapshot,
)
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_OPERATION
from app.security.authority_files import read_authority_file

_AUTHORITY_DIR = Path('/run/kaori/automation-worker-authority')
_SCHEMA = 'kaori.automation.remote_runtime_measurement.v1'
_HEX = re.compile(r'[a-f0-9]{64}')
_EE = re.compile(r'sha256:[a-f0-9]{64}')
_IDENTITY = re.compile(r'[A-Za-z0-9][A-Za-z0-9._@:-]{0,127}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')
_MAX_AGE = timedelta(seconds=60)
_MAX_VALIDITY = timedelta(minutes=5)


@dataclass(frozen=True, slots=True, repr=False)
class RuntimeMeasurementEvidence:
    fingerprint: str
    measured_at: datetime
    expires_at: datetime
    runtime_activation_authorized: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _digest(value: object) -> bool:
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


def _actor(value: object) -> bool:
    return type(value) is int and value > 0


def _time(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.utcoffset() == timedelta(0) and parsed.isoformat() == value else None


def _read_measurement_file(name: str) -> bytes | None:
    if name != 'runtime-root.pub' and re.fullmatch(r'measurement-[a-f0-9]{64}\.json', name) is None:
        return None
    return read_authority_file(_AUTHORITY_DIR, name)


def _selector(
    request: dict[str, Any],
    ack: dict[str, Any],
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    worker_identity: str,
    runtime_identity: str,
    request_fingerprint: str,
) -> dict[str, Any] | None:
    # Both inputs originate from the locked canonical ledger readers.
    if (
        request.get('connection_id') != connection_id
        or ack.get('connection_id') != connection_id
        or request.get('requested_by') != maker_id
        or ack.get('requested_by') != maker_id
        or ack.get('acknowledged_by') != checker_id
        or request.get('request_fingerprint') != request_fingerprint
        or ack.get('request_fingerprint') != request_fingerprint
        or not _digest(ack.get('acknowledgement_fingerprint'))
        or request.get('profile_sha') != SOURCE_CANDIDATE_SHA
        or request.get('remote_candidate_sha') != REMOTE_CANDIDATE_SHA
        or request.get('expires_at') != ack.get('expires_at')
        or any(
            not _digest(request.get(key))
            for key in ('inventory_fingerprint', 'host_registry_fingerprint', 'access_fingerprint')
        )
        or not isinstance(request.get('execution_environment_digest'), str)
        or _EE.fullmatch(request['execution_environment_digest']) is None
        or any(
            record.get(flag) is not False
            for record in (request, ack)
            for flag in ('runtime_activation_authorized', 'execution_authorized', 'mutation_authorized')
        )
    ):
        return None
    return {
        'repository': 'OXY7O/kaori-operations',
        'operation': REMOTE_OPERATION,
        'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
        'profile_sha': SOURCE_CANDIDATE_SHA,
        'execution_environment_digest': request['execution_environment_digest'],
        'ansible_core_version': ANSIBLE_CORE_VERSION,
        'ansible_runner_version': ANSIBLE_RUNNER_VERSION,
        'queue': 'automation',
        'worker_identity': worker_identity,
        'runtime_identity': runtime_identity,
        'connection_id': connection_id,
        'maker_id': maker_id,
        'checker_id': checker_id,
        'request_fingerprint': request_fingerprint,
        'acknowledgement_fingerprint': ack['acknowledgement_fingerprint'],
        'inventory_fingerprint': request['inventory_fingerprint'],
        'host_registry_fingerprint': request['host_registry_fingerprint'],
        'access_fingerprint': request['access_fingerprint'],
    }


def _verify_receipt(
    selector: dict[str, Any], *, acknowledged_at: datetime, deadline: datetime, now: datetime
) -> RuntimeMeasurementEvidence | None:
    name = 'measurement-' + sha256(canonical_statement(selector)).hexdigest() + '.json'
    pin, raw = _read_measurement_file('runtime-root.pub'), _read_measurement_file(name)
    if pin is None or raw is None:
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
            'measured_image_digest',
            'measurement_evidence_ref',
            'provenance_evidence_ref',
            'target_authority_ref',
            'measurer_id',
            'measured_at',
            'issued_at',
            'expires_at',
        }:
            return None
        if (
            payload['schema'] != _SCHEMA
            or payload['state'] != 'active'
            or canonical_statement({'selector': payload['selector']}) != canonical_statement({'selector': selector})
            or payload['measured_image_digest'] != selector['execution_environment_digest']
            or not _actor(payload['measurer_id'])
            or payload['measurer_id'] in (selector['maker_id'], selector['checker_id'])
            or any(
                not _digest(payload[key])
                for key in ('measurement_evidence_ref', 'provenance_evidence_ref', 'target_authority_ref')
            )
        ):
            return None
        measured, issued, expires = (_time(payload[key]) for key in ('measured_at', 'issued_at', 'expires_at'))
        if (
            measured is None
            or issued is None
            or expires is None
            or not acknowledged_at <= measured <= issued <= now < expires <= deadline
            or now - measured > _MAX_AGE
            or not timedelta(0) < expires - issued <= _MAX_VALIDITY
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
        # The measurement freshness deadline may be shorter than receipt expiry.
        freshness = min(expires, measured + _MAX_AGE)
        if now >= freshness:
            return None
        return RuntimeMeasurementEvidence(sha256(raw.strip()).hexdigest(), measured, freshness)
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return None


class _ActivationScope(TypedDict):
    connection_id: int
    maker_id: int
    checker_id: int
    request_fingerprint: str


def _valid_measurement_scope(
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
    now: datetime,
) -> bool:
    return not (
        not all(_actor(value) for value in (connection_id, maker_id, checker_id))
        or maker_id == checker_id
        or not _digest(request_fingerprint)
        or not isinstance(now, datetime)
        or now.utcoffset() is None
        or any(
            not isinstance(value, str) or _IDENTITY.fullmatch(value) is None
            for value in (worker_identity, runtime_identity)
        )
    )


def _read_locked_measurement(
    *,
    request: dict[str, Any],
    ack: dict[str, Any],
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
    now: datetime,
) -> RuntimeMeasurementEvidence | None:
    """Verify the receipt against one independently qualified canonical locked pass.

    Internal composition only: callers must derive request and acknowledgement
    from their own current locked ledger read and repeat that read before
    accepting evidence. This function accepts no external request authority.
    """
    if not _valid_measurement_scope(
        connection_id=connection_id,
        maker_id=maker_id,
        checker_id=checker_id,
        request_fingerprint=request_fingerprint,
        worker_identity=worker_identity,
        runtime_identity=runtime_identity,
        now=now,
    ):
        return None
    selector = _selector(
        request,
        ack,
        connection_id=connection_id,
        maker_id=maker_id,
        checker_id=checker_id,
        worker_identity=worker_identity,
        runtime_identity=runtime_identity,
        request_fingerprint=request_fingerprint,
    )
    acknowledged_at, deadline = (_time(ack.get(key)) for key in ('acknowledged_at', 'expires_at'))
    if selector is None or acknowledged_at is None or deadline is None or not acknowledged_at <= now < deadline:
        return None
    return _verify_receipt(selector, acknowledged_at=acknowledged_at, deadline=deadline, now=now)


def resolve_remote_runtime_measurement(
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
    now: datetime,
) -> RuntimeMeasurementEvidence | None:
    """Read current signed measurement evidence under caller-owned transaction locks.

    Worker and runtime identity must come from trusted deployment context, not
    request parameters. This service is not a worker entrypoint or live OCI
    attestor. Missing upstream acceptance remains a separate hard blocker.
    """
    if not _valid_measurement_scope(
        connection_id=connection_id,
        maker_id=maker_id,
        checker_id=checker_id,
        request_fingerprint=request_fingerprint,
        worker_identity=worker_identity,
        runtime_identity=runtime_identity,
        now=now,
    ):
        return None
    ack_scope: _ActivationScope = {
        'connection_id': connection_id,
        'maker_id': maker_id,
        'checker_id': checker_id,
        'request_fingerprint': request_fingerprint,
    }
    snapshot = review_current_activation_snapshot(**ack_scope, now=now)
    if snapshot is None:
        return None
    _, request, ack = snapshot
    evidence = _read_locked_measurement(
        request=request,
        ack=ack,
        **ack_scope,
        worker_identity=worker_identity,
        runtime_identity=runtime_identity,
        now=now,
    )
    if evidence is None:
        return None
    # No cached measurement or request can survive a changed/revoked ledger.
    final_snapshot = review_current_activation_snapshot(**ack_scope, now=now)
    if final_snapshot != snapshot or final_snapshot is None:
        return None
    _, final_request, final_ack = final_snapshot
    final_evidence = _read_locked_measurement(
        request=final_request,
        ack=final_ack,
        **ack_scope,
        worker_identity=worker_identity,
        runtime_identity=runtime_identity,
        now=now,
    )
    return evidence if final_evidence == evidence else None
