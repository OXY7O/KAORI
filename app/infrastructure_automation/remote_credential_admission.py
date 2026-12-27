"""Independent exact credential transition admission receipt (#5562).

Only the locked transition owner may supply the canonical review. This is
approval for the bounded replacement scope, not runtime/material permission.
No provider I/O, signer, persistence or operation registration.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import select, text

from app.access.scope_policy import lock_explicit_permissions
from app.common.credential_version_proof import (
    canonical_statement,
    verify_statement,
)
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_activation_request import (
    _ACK_ACTION,
    _ACTION,
    _PERMISSIONS,
    _latest_ack,
    _latest_request,
    review_current_activation_acknowledgement,
    review_current_activation_request,
)
from app.infrastructure_automation.remote_attempt_authority import (
    ConsumedAttemptAuthority,
    ReadOnlyAttemptIntent,
    attempt_intent_wire,
    consumed_attempt_current,
    decode_attempt_intent,
)
from app.infrastructure_automation.remote_credential_transition import RemoteCredentialTransitionReview
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_OPERATION
from app.infrastructure_automation.remote_runtime_measurement import (
    _AUTHORITY_DIR,
    RuntimeMeasurementEvidence,
    _time,
    _verify_receipt,
)
from app.infrastructure_automation.remote_runtime_measurement import (
    _selector as _measurement_selector,
)
from app.infrastructure_automation.remote_runtime_preparation import resolve_current_runtime_preparation
from app.models.audit import AuditEvent
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.security.authority_files import read_authority_file

_SCHEMA = 'kaori.automation.remote_credential_transition_admission.v1'
_HEX = re.compile(r'[a-f0-9]{64}')
_IDENTITY = re.compile(r'[A-Za-z0-9][A-Za-z0-9._@:-]{0,127}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


@dataclass(frozen=True, slots=True, repr=False)
class TransitionAdmissionReceipt:
    fingerprint: str
    issued_at: datetime
    expires_at: datetime
    execution_authorized: bool = False
    mutation_authorized: bool = False
    issuer_id: int | None = None
    source_acceptance_ref: str | None = None
    target_authority_ref: str | None = None
    attempt_intent: ReadOnlyAttemptIntent | None = None


def _digest(value: object) -> bool:
    return type(value) is str and _HEX.fullmatch(value) is not None


def _actor(value: object) -> bool:
    return type(value) is int and value > 0


def _selector(
    review: RemoteCredentialTransitionReview,
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
) -> dict[str, Any] | None:
    if (
        type(review) is not RemoteCredentialTransitionReview
        or review.execution_authorized is not False
        or review.mutation_authorized is not False
        or len(review.members) != 3
        or len({member.assignment_id for member in review.members}) != 3
        or len({member.asset_id for member in review.members}) != 3
        or len(
            {identity for member in review.members for identity in (member.local_policy_id, member.remote_policy_id)}
        )
        != 6
        or not all(_actor(value) for value in (connection_id, maker_id, checker_id))
        or maker_id == checker_id
        or not all(
            _digest(value) for value in (request_fingerprint, review.fingerprint, review.preparation_fingerprint)
        )
        or any(not _digest(member.fingerprint) for member in review.members)
        or any(
            not isinstance(value, str) or _IDENTITY.fullmatch(value) is None
            for value in (worker_identity, runtime_identity)
        )
        or review.expires_at.utcoffset() is None
    ):
        return None
    return {
        'repository': 'OXY7O/kaori-operations',
        'profile_sha': SOURCE_CANDIDATE_SHA,
        'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
        'operation': REMOTE_OPERATION,
        'connection_id': connection_id,
        'maker_id': maker_id,
        'checker_id': checker_id,
        'request_fingerprint': request_fingerprint,
        'worker_identity': worker_identity,
        'runtime_identity': runtime_identity,
        'preparation_fingerprint': review.preparation_fingerprint,
        'transition_fingerprint': review.fingerprint,
        'expires_at': review.expires_at.isoformat(),
    }


def _transition_payload_matches(
    payload: Any, signature: Any, selector: dict[str, Any], maker_id: int, checker_id: int
) -> bool:
    if type(payload) is not dict:
        return False
    v2 = payload.get('schema') == 'kaori.automation.remote_credential_transition_admission.v2'
    return not (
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
        or payload['state'] != 'replacement_approved'
        or canonical_statement({'selector': payload['selector']}) != canonical_statement({'selector': selector})
        or not _actor(payload['issuer_id'])
        or payload['issuer_id'] in (maker_id, checker_id)
        or not all(_digest(payload[field]) for field in ('source_acceptance_ref', 'target_authority_ref'))
        or type(signature) is not str
        or _SIGNATURE.fullmatch(signature) is None
    )


def read_transition_admission(
    review: RemoteCredentialTransitionReview,
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
    now: datetime,
    _consumed: ConsumedAttemptAuthority | None = None,
) -> TransitionAdmissionReceipt | None:
    """Resolve independent approval of the exact locked predecessor scope.

    The caller must derive review through the canonical locked reader in the
    same transaction, and re-read the receipt before commit/rollback. This
    does not requalify the changed post-replacement scope or consume a permit.
    """
    try:
        selector = _selector(
            review,
            connection_id=connection_id,
            maker_id=maker_id,
            checker_id=checker_id,
            request_fingerprint=request_fingerprint,
            worker_identity=worker_identity,
            runtime_identity=runtime_identity,
        )
        if (
            selector is None
            or now.utcoffset() is None
            or (not consumed_attempt_current(_consumed, now=now) if _consumed is not None else now >= review.expires_at)
        ):
            return None
        actual = now
        now = _consumed.consumed_at if _consumed is not None else actual
        name = 'transition-' + sha256(canonical_statement(selector)).hexdigest() + '.json'
        root = read_authority_file(_AUTHORITY_DIR, 'transition-root.pub')
        measurement_root = read_authority_file(_AUTHORITY_DIR, 'runtime-root.pub')
        raw = read_authority_file(_AUTHORITY_DIR, name)
        if root is None or measurement_root is None or raw is None:
            return None
        key = root.decode('ascii').strip()
        measurement_key = measurement_root.decode('ascii').strip()
        if not _digest(key) or not _digest(measurement_key) or key == measurement_key:
            return None
        envelope = json.loads(raw)
        if type(envelope) is not dict or set(envelope) != {'payload', 'signature'}:
            return None
        if canonical_statement(envelope) != raw.strip():
            return None
        payload, signature = envelope['payload'], envelope['signature']
        if not _transition_payload_matches(payload, signature, selector, maker_id, checker_id):
            return None
        issued, expires = (_time(payload[field]) for field in ('issued_at', 'expires_at'))
        if (
            issued is None
            or expires is None
            or not issued <= now < expires <= review.expires_at
            or not timedelta(0) < expires - issued <= timedelta(seconds=60)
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
        if any(
            read_authority_file(_AUTHORITY_DIR, filename) != original
            for filename, original in (
                ('transition-root.pub', root),
                ('runtime-root.pub', measurement_root),
                (name, raw),
            )
        ):
            return None
        v2 = payload['schema'] == 'kaori.automation.remote_credential_transition_admission.v2'
        intent = decode_attempt_intent(canonical_statement(payload['attempt_intent'])) if v2 else None
        if v2 and (
            intent is None
            or (
                intent.request_fingerprint != request_fingerprint
                or intent.preparation_fingerprint != review.preparation_fingerprint
                or intent.transition_fingerprint != review.fingerprint
                or intent.target_authority_ref != payload['target_authority_ref']
                or intent.freshness_expires_at != expires
                or now >= intent.not_after
            )
        ):
            return None
        if _consumed is not None and (
            intent is None
            or sha256(attempt_intent_wire(intent)).hexdigest() != _consumed.intent_fingerprint
            or _consumed.transition_receipt_fingerprint != sha256(raw.strip()).hexdigest()
            or _consumed.freshness_expires_at != expires
            or not consumed_attempt_current(_consumed, now=actual)
        ):
            return None
        return TransitionAdmissionReceipt(
            sha256(raw.strip()).hexdigest(),
            issued,
            expires,
            issuer_id=payload['issuer_id'],
            source_acceptance_ref=payload['source_acceptance_ref'],
            target_authority_ref=payload['target_authority_ref'],
            attempt_intent=intent,
        )
    except (AttributeError, TypeError, UnicodeError, ValueError, RecursionError):
        return None


@dataclass(frozen=True, slots=True, repr=False)
class _TransitionMeasurementSnapshot:
    """Exact immutable predecessor evidence, valid only within its locked transaction."""

    request_wire: bytes
    acknowledgement_wire: bytes
    selector_wire: bytes
    measurement: RuntimeMeasurementEvidence
    connection_id: int
    maker_id: int
    checker_id: int
    acknowledged_at: datetime
    deadline: datetime


def _capture_transition_measurement(
    review: RemoteCredentialTransitionReview,
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
) -> _TransitionMeasurementSnapshot | None:
    """Re-derive the same preparation before changing the predecessor grants."""
    preparation = resolve_current_runtime_preparation(
        connection_id=connection_id,
        maker_id=maker_id,
        checker_id=checker_id,
        request_fingerprint=request_fingerprint,
        worker_identity=worker_identity,
        runtime_identity=runtime_identity,
    )
    if preparation is None or preparation.fingerprint != review.preparation_fingerprint:
        return None
    now = datetime.now(UTC)
    ack = review_current_activation_acknowledgement(
        connection_id=connection_id,
        maker_id=maker_id,
        checker_id=checker_id,
        request_fingerprint=request_fingerprint,
        now=now,
    )
    request = review_current_activation_request(connection_id=connection_id, actor_id=maker_id, now=now)
    if ack is None or request is None:
        return None
    selector = _measurement_selector(
        request,
        ack,
        connection_id=connection_id,
        maker_id=maker_id,
        checker_id=checker_id,
        request_fingerprint=request_fingerprint,
        worker_identity=worker_identity,
        runtime_identity=runtime_identity,
    )
    acknowledged_at, deadline = _time(ack.get('acknowledged_at')), _time(ack.get('expires_at'))
    if selector is None or acknowledged_at is None or deadline is None:
        return None
    snapshot = _TransitionMeasurementSnapshot(
        canonical_statement(request),
        canonical_statement(ack),
        canonical_statement(selector),
        preparation.measurement,
        connection_id,
        maker_id,
        checker_id,
        acknowledged_at,
        min(deadline, review.expires_at),
    )
    return snapshot if _transition_measurement_current(snapshot) else None


def _transition_measurement_current(
    snapshot: _TransitionMeasurementSnapshot, *, _consumed: ConsumedAttemptAuthority | None = None
) -> bool:
    """Recheck exact ledger and signed measurement after the grant replacement.

    The prior local-active/remote-draft predicate is deliberately not called
    after staging. This only works within the original locked transaction;
    it does not establish ongoing admitted authority in a new transaction.
    """
    try:
        if type(snapshot) is not _TransitionMeasurementSnapshot:
            return False
        now = datetime.now(UTC)
        if _consumed is None:
            if now >= min(snapshot.deadline, snapshot.measurement.expires_at):
                return False
            proof_time = now
        else:
            if (
                not consumed_attempt_current(_consumed, now=now)
                or _consumed.measurement_fingerprint != snapshot.measurement.fingerprint
                or not snapshot.measurement.measured_at
                <= _consumed.consumed_at
                < min(snapshot.deadline, snapshot.measurement.expires_at)
            ):
                return False
            proof_time = _consumed.consumed_at
        for actor_id in sorted((snapshot.maker_id, snapshot.checker_id)):
            if not lock_explicit_permissions(actor_id, _PERMISSIONS):
                return False

        def ledger_current() -> bool:
            request = _latest_request(snapshot.connection_id)
            ack = _latest_ack(snapshot.connection_id)
            return (
                request is not None
                and ack is not None
                and request.action == _ACTION
                and ack.action == _ACK_ACTION
                and request.actor_user_id == snapshot.maker_id
                and ack.actor_user_id == snapshot.checker_id
                and isinstance(request.metadata_json, dict)
                and isinstance(ack.metadata_json, dict)
                and canonical_statement(request.metadata_json) == snapshot.request_wire
                and canonical_statement(ack.metadata_json) == snapshot.acknowledgement_wire
            )

        if not ledger_current():
            return False
        selector = json.loads(snapshot.selector_wire)
        ack = json.loads(snapshot.acknowledgement_wire)
        deadline = _time(ack.get('expires_at'))
        if deadline is None:
            return False
        measured = _verify_receipt(
            selector, acknowledged_at=snapshot.acknowledged_at, deadline=deadline, now=proof_time
        )
        return (
            measured == snapshot.measurement
            and ledger_current()
            and (
                consumed_attempt_current(_consumed, now=datetime.now(UTC)) and datetime.now(UTC) < deadline
                if _consumed is not None
                else datetime.now(UTC) < min(snapshot.deadline, snapshot.measurement.expires_at)
            )
        )
    except Exception:
        return False


_CONSUMPTION_TARGET = 'automation_remote_transition_consumption'
_CONSUMPTION_ACTION = 'automation.remote.transition_consumption_staged'


def _transition_unconsumed(snapshot: _TransitionMeasurementSnapshot, *, request_fingerprint: str) -> bool:
    """Lock the canonical request before checking any consumption marker.

    The caller must already own the canonical transition transaction and
    locks. An absent marker alone is never evidence of admission.
    """
    try:
        session = db.session()
        if (
            not _digest(request_fingerprint)
            or not session.in_transaction()
            or session.new
            or session.dirty
            or session.deleted
            or session.get_bind().dialect.name != 'postgresql'
            or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
        ):
            return False
        request = _latest_request(snapshot.connection_id)
        if (
            request is None
            or request.action != _ACTION
            or request.actor_user_id != snapshot.maker_id
            or not isinstance(request.metadata_json, dict)
            or request.metadata_json.get('request_fingerprint') != request_fingerprint
            or canonical_statement(request.metadata_json) != snapshot.request_wire
        ):
            return False
        existing = session.execute(
            select(AuditEvent.id)
            .where(
                AuditEvent.target_type == _CONSUMPTION_TARGET,
                AuditEvent.target_id == request_fingerprint,
            )
            .limit(1)
        ).first()
        return existing is None
    except Exception:
        return False


def _stage_transition_consumption(
    *,
    snapshot: _TransitionMeasurementSnapshot,
    review: RemoteCredentialTransitionReview,
    receipt: TransitionAdmissionReceipt,
    request_fingerprint: str,
    replacement_fingerprint: str,
) -> str | None:
    """Stage the exact non-authorizing consumption marker in the same transaction.

    A future admitted owner must combine this marker with permanent canonical
    revision state, revocation and retention protection. This module never
    commits or dispatches; the current rehearsal always rolls back.
    """
    if (
        not _transition_unconsumed(snapshot, request_fingerprint=request_fingerprint)
        or not _digest(replacement_fingerprint)
        or type(receipt) is not TransitionAdmissionReceipt
        or receipt.execution_authorized is not False
        or receipt.mutation_authorized is not False
        or not _digest(receipt.fingerprint)
    ):
        return None
    now = datetime.now(UTC)
    deadline = min(snapshot.deadline, snapshot.measurement.expires_at, review.expires_at, receipt.expires_at)
    if not receipt.issued_at <= now < deadline:
        return None
    material = {
        'schema_version': 1,
        'status': 'transition_consumption_staged',
        'connection_id': snapshot.connection_id,
        'maker_id': snapshot.maker_id,
        'checker_id': snapshot.checker_id,
        'request_fingerprint': request_fingerprint,
        'transition_fingerprint': review.fingerprint,
        'admission_fingerprint': receipt.fingerprint,
        'measurement_fingerprint': snapshot.measurement.fingerprint,
        'replacement_fingerprint': replacement_fingerprint,
        'recorded_at': now.isoformat(),
        'expires_at': deadline.isoformat(),
        'runtime_activation_authorized': False,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    fingerprint = payload_fingerprint(material)
    db.session.add(
        AuditEvent(
            actor_user_id=snapshot.checker_id,
            target_type=_CONSUMPTION_TARGET,
            target_id=request_fingerprint,
            action=_CONSUMPTION_ACTION,
            summary='Credential transition consumption candidate staged; no execution authority.',
            metadata_json={**material, 'consumption_fingerprint': fingerprint},
        )
    )
    db.session.flush()
    return fingerprint
