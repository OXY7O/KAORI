"""Independent read-only runtime admission evidence for the Kubespray pilot (#4799).

This is a verification boundary, not an activation transition or dispatch
permit. The independent issuer and an atomic, current consuming path must
be separately admitted before this evidence can affect runtime state.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import TypedDict

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_attempt_authority import (
    ConsumedAttemptAuthority,
    ReadOnlyAttemptIntent,
    attempt_intent_wire,
    consumed_attempt_current,
    decode_attempt_intent,
)
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_OPERATION
from app.infrastructure_automation.remote_runtime_measurement import (
    _AUTHORITY_DIR,
    _IDENTITY,
    _actor,
    _digest,
    _time,
)
from app.infrastructure_automation.remote_runtime_preparation import (
    RemoteRuntimePreparation,
    _AcknowledgementScope,
    _read_preparation_pass,
)
from app.security.authority_files import read_authority_file

_ADMISSION_ROOT = 'runtime-admission-root.pub'
_MEASUREMENT_ROOT = 'runtime-root.pub'
_TRANSITION_ROOT = 'transition-root.pub'
_SCHEMA = 'kaori.automation.remote_runtime_admission.v1'
_SIGNATURE = re.compile(r'[a-f0-9]{128}')
_MAX_VALIDITY = timedelta(seconds=60)


class _Scope(TypedDict):
    connection_id: int
    maker_id: int
    checker_id: int
    request_fingerprint: str
    worker_identity: str
    runtime_identity: str


@dataclass(frozen=True, slots=True, repr=False)
class RemoteRuntimeAdmissionEvidence:
    fingerprint: str
    preparation_fingerprint: str
    expires_at: datetime
    runtime_activation_authorized: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False
    issuer_id: int | None = None
    source_acceptance_ref: str | None = None
    target_authority_ref: str | None = None
    attempt_intent: ReadOnlyAttemptIntent | None = None
    attempt_authority: ConsumedAttemptAuthority | None = None

    @property
    def attempt_expires_at(self) -> datetime:
        # expires_at always means fresh receipt, without silent extension.
        return self.attempt_authority.expires_at if self.attempt_authority is not None else self.expires_at


def read_current_remote_runtime_admission(
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
) -> RemoteRuntimeAdmissionEvidence | None:
    """Resolve an external decision against the exact, locked canonical preparation.

    The two authority references are issuer assertions, not endorsements
    derived from a Draft, a QA run, or a measurement. The verified receipt
    alone cannot enable a connection, access material, SSH, or queue a job.
    """
    scope: _Scope = {
        'connection_id': connection_id,
        'maker_id': maker_id,
        'checker_id': checker_id,
        'request_fingerprint': request_fingerprint,
        'worker_identity': worker_identity,
        'runtime_identity': runtime_identity,
    }
    if (
        not all(_actor(value) for value in (connection_id, maker_id, checker_id))
        or maker_id == checker_id
        or not _digest(request_fingerprint)
        or any(
            not isinstance(value, str) or _IDENTITY.fullmatch(value) is None
            for value in (worker_identity, runtime_identity)
        )
    ):
        return None
    try:
        context = _read_current_admission_and_preparation(scope)
        return context[0] if context is not None else None
    except (AttributeError, TypeError, UnicodeError, ValueError, RecursionError):
        return None


def _read_current_admission_and_preparation(
    scope: _Scope,
) -> tuple[RemoteRuntimeAdmissionEvidence, RemoteRuntimePreparation] | None:
    """Verify receipt within exactly two independently qualified locked passes."""
    ack_scope: _AcknowledgementScope = {
        'connection_id': scope['connection_id'],
        'maker_id': scope['maker_id'],
        'checker_id': scope['checker_id'],
        'request_fingerprint': scope['request_fingerprint'],
    }

    def read():
        return _read_preparation_pass(
            ack_scope, worker_identity=scope['worker_identity'], runtime_identity=scope['runtime_identity']
        )

    first = read()
    if first is None:
        return None
    prepared = first[2]
    evidence = _read_bound_runtime_admission(prepared, scope, current=lambda: read() == first)
    return (evidence, prepared) if evidence is not None else None


def _read_bound_runtime_admission(
    prepared: RemoteRuntimePreparation,
    scope: _Scope,
    *,
    current: Callable[[], bool],
    _validate: Callable[[RemoteRuntimeAdmissionEvidence], bool] | None = None,
    _consumed: ConsumedAttemptAuthority | None = None,
) -> RemoteRuntimeAdmissionEvidence | None:
    """Verify an exact receipt against previously qualified transaction context.

    The locked owner must independently recheck its predecessor or replacement
    state. This is neither a caller-supplied permit nor a transaction owner.
    """
    try:
        maker_id, checker_id = scope['maker_id'], scope['checker_id']
        if type(prepared) is not RemoteRuntimePreparation or not all(
            _digest(value) for value in (prepared.fingerprint, prepared.measurement.fingerprint)
        ):
            return None
        selector = {
            **scope,
            'repository': 'OXY7O/kaori-operations',
            'profile_sha': SOURCE_CANDIDATE_SHA,
            'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
            'operation': REMOTE_OPERATION,
            'preparation_fingerprint': prepared.fingerprint,
            'measurement_fingerprint': prepared.measurement.fingerprint,
        }
        name = 'runtime-admission-' + sha256(canonical_statement(selector)).hexdigest() + '.json'
        evidence = {
            filename: read_authority_file(_AUTHORITY_DIR, filename)
            for filename in (_ADMISSION_ROOT, _MEASUREMENT_ROOT, _TRANSITION_ROOT, name)
        }
        admission, measurement, transition, raw = (
            evidence[_ADMISSION_ROOT],
            evidence[_MEASUREMENT_ROOT],
            evidence[_TRANSITION_ROOT],
            evidence[name],
        )
        if admission is None or measurement is None or raw is None:
            return None
        key, measurement_key = admission.decode('ascii').strip(), measurement.decode('ascii').strip()
        transition_key = transition.decode('ascii').strip() if transition is not None else None
        if (
            not _digest(key)
            or not _digest(measurement_key)
            or (transition is not None and not _digest(transition_key))
            or key in (measurement_key, transition_key)
        ):
            return None
        envelope = json.loads(raw)
        if (
            type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != raw
        ):
            return None
        payload, signature = envelope['payload'], envelope['signature']
        if type(payload) is not dict:
            return None
        v2 = payload.get('schema') == 'kaori.automation.remote_runtime_admission.v2'
        if (
            set(payload)
            != (
                {
                    'schema',
                    'state',
                    'selector',
                    'issuer_id',
                    'source_acceptance_ref',
                    'target_authority_ref',
                    'issued_at',
                    'expires_at',
                }
                | ({'attempt_intent'} if v2 else set())
            )
            or (not v2 and payload['schema'] != _SCHEMA)
            or payload['state'] != 'read_only_activation_approved'
            or canonical_statement({'selector': payload['selector']}) != canonical_statement({'selector': selector})
            or not _actor(payload['issuer_id'])
            or payload['issuer_id'] in (maker_id, checker_id)
            or not all(_digest(payload[field]) for field in ('source_acceptance_ref', 'target_authority_ref'))
            or type(signature) is not str
            or _SIGNATURE.fullmatch(signature) is None
        ):
            return None
        issued, expires = (_time(payload[field]) for field in ('issued_at', 'expires_at'))
        actual = datetime.now(UTC)
        if _consumed is not None and (not v2 or not consumed_attempt_current(_consumed, now=actual)):
            return None
        now = _consumed.consumed_at if _consumed is not None else actual
        if (
            issued is None
            or expires is None
            or not prepared.measurement.measured_at <= issued <= now < expires <= prepared.expires_at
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
        intent = decode_attempt_intent(canonical_statement(payload['attempt_intent'])) if v2 else None
        if v2 and (
            intent is None
            or (
                intent.request_fingerprint != scope['request_fingerprint']
                or intent.measurement_fingerprint != prepared.measurement.fingerprint
                or intent.preparation_fingerprint != prepared.fingerprint
                or intent.target_authority_ref != payload['target_authority_ref']
                or intent.freshness_expires_at != expires
                or now >= intent.not_after
            )
        ):
            return None
        if _consumed is not None and (
            intent is None
            or sha256(attempt_intent_wire(intent)).hexdigest() != _consumed.intent_fingerprint
            or _consumed.admission_fingerprint != sha256(raw).hexdigest()
            or _consumed.measurement_fingerprint != prepared.measurement.fingerprint
            or _consumed.freshness_expires_at != expires
        ):
            return None
        candidate = RemoteRuntimeAdmissionEvidence(
            sha256(raw).hexdigest(),
            prepared.fingerprint,
            expires,
            issuer_id=payload['issuer_id'],
            source_acceptance_ref=payload['source_acceptance_ref'],
            target_authority_ref=payload['target_authority_ref'],
            attempt_intent=intent,
            attempt_authority=_consumed,
        )
        # The private callback can only reject this verified candidate.
        # Recheck all scope and exact signed bytes AFTER its locked validation.
        if (
            (_validate is not None and not _validate(candidate))
            or not current()
            or any(read_authority_file(_AUTHORITY_DIR, filename) != observed for filename, observed in evidence.items())
            or (
                not consumed_attempt_current(_consumed, now=datetime.now(UTC))
                if _consumed is not None
                else expires <= datetime.now(UTC)
            )
        ):
            return None
        return candidate
    except (AttributeError, TypeError, UnicodeError, ValueError, RecursionError):
        return None
