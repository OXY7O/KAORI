"""Read both current runtime decision selectors under canonical predecessor locks.

No grant, transition, admission or provider signing. Only the protected
registered reviewer challenge can ask the DB-only reader for exact current
measurement/preparation and transition fingerprints.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_attempt_authority import (
    ConsumedAttemptAuthority,
    ReadOnlyAttemptIntent,
    attempt_intent_wire,
    build_attempt_intent,
    consumed_attempt_current,
    decode_attempt_intent,
)
from app.infrastructure_automation.remote_credential_admission import _selector as transition_selector
from app.infrastructure_automation.remote_credential_transition import (
    RemoteCredentialTransitionReview,
    _review_prepared_replacement_pass,
)
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_OPERATION
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence, _time
from app.infrastructure_automation.remote_runtime_preparation import (
    RemoteRuntimeLedger,
    RemoteRuntimePreparation,
    _discover_runtime_ledger_scope,
    _read_preparation_pass,
)
from app.infrastructure_automation.security_review import begin_security_review_transaction
from scripts.devcontainer.preflight_refusal_stage import ProjectionOwnerStage
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    appointment_fingerprint,
    authority_policy,
    read_protected_appointment,
    verify_role_proof,
)

_HEX = re.compile(r'[a-f0-9]{64}')
_WORKER = re.compile(r'automation@[A-Za-z0-9_.-]{1,64}')
_SCOPE = {'worker_identity', 'runtime_identity', 'request_fingerprint', 'measurement_fingerprint'}


def _hex(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


def valid_scope(scope: dict) -> bool:
    return (
        type(scope) is dict
        and set(scope) == _SCOPE
        and type(scope.get('worker_identity')) is str
        and _WORKER.fullmatch(scope['worker_identity']) is not None
        and all(_hex(scope.get(k)) for k in _SCOPE - {'worker_identity'})
    )


def decision_read_ref(p: PrincipalAppointment, scope: dict) -> str:
    if not valid_scope(scope):
        raise ValueError('Exact current measurement scope required.')
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.runtime_decision_read.v1',
                'appointment': appointment_fingerprint(p),
                'project': p.project,
                'connection_id': p.connection_id,
                'scope': scope,
            }
        )
    ).hexdigest()


@dataclass(frozen=True, slots=True, repr=False)
class DecisionProjection:
    appointment: str
    project: str
    nonce: str
    scope: dict
    admission_selector: dict
    transition_selector: dict
    target_authority_ref: str
    measured_at: datetime
    expires_at: datetime
    attempt_intent: ReadOnlyAttemptIntent


def encode_projection(value: DecisionProjection) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.runtime_decision_projection.v2',
            'appointment': value.appointment,
            'project': value.project,
            'nonce': value.nonce,
            'scope': value.scope,
            'admission_selector': value.admission_selector,
            'transition_selector': value.transition_selector,
            'target_authority_ref': value.target_authority_ref,
            'measured_at': value.measured_at.isoformat(),
            'expires_at': value.expires_at.isoformat(),
            'attempt_intent': json.loads(attempt_intent_wire(value.attempt_intent)),
        }
    )


def attempt_matches_projection(
    projection: DecisionProjection, authority: ConsumedAttemptAuthority | None, *, expires_at: datetime, now: datetime
) -> bool:
    """Transport outer bound only; current owner DB still authenticates consumption."""
    if authority is None:
        return now < expires_at <= projection.expires_at
    return (
        consumed_attempt_current(authority, now=now)
        and authority.intent_fingerprint == sha256(attempt_intent_wire(projection.attempt_intent)).hexdigest()
        and authority.measurement_fingerprint == projection.scope['measurement_fingerprint']
        and projection.measured_at <= authority.consumed_at < projection.expires_at
        and authority.freshness_expires_at == projection.expires_at
        and expires_at == authority.expires_at <= projection.attempt_intent.not_after
    )


def _common(p: PrincipalAppointment, scope: dict, maker: int, checker: int, preparation: str) -> dict:
    policy = authority_policy(p)
    if (
        not valid_scope(scope)
        or not all(type(a) is int and a > 0 for a in (maker, checker))
        or maker == checker
        or not _hex(preparation)
    ):
        raise ValueError()
    if set((maker, checker)) & {
        policy.reviewer_id,
        policy.observer_id,
        policy.provenance_verifier_id,
        policy.custodian_id,
    }:
        raise ValueError()
    return {
        'repository': 'OXY7O/kaori-operations',
        'profile_sha': SOURCE_CANDIDATE_SHA,
        'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
        'operation': REMOTE_OPERATION,
        'connection_id': p.connection_id,
        'maker_id': maker,
        'checker_id': checker,
        'request_fingerprint': scope['request_fingerprint'],
        'worker_identity': scope['worker_identity'],
        'runtime_identity': scope['runtime_identity'],
        'preparation_fingerprint': preparation,
    }


def decode_projection(
    raw: bytes, p: PrincipalAppointment, scope: dict, *, nonce: str, now: datetime
) -> DecisionProjection | None:
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 16384 or not _hex(nonce) or now.utcoffset() != timedelta(0):
            return None
        obj = json.loads(raw)
        if (
            obj['appointment'] != appointment_fingerprint(p)
            or obj['project'] != p.project
            or obj['nonce'] != nonce
            or obj['scope'] != scope
        ):
            return None
        a, t = obj['admission_selector'], obj['transition_selector']
        common = _common(p, scope, a['maker_id'], a['checker_id'], a['preparation_fingerprint'])
        measured, expires = _time(obj['measured_at']), _time(obj['expires_at'])
        if measured is None or expires is None or not measured <= now < expires <= measured + timedelta(seconds=60):
            return None
        if (
            a != {**common, 'measurement_fingerprint': scope['measurement_fingerprint']}
            or t != {**common, 'transition_fingerprint': t['transition_fingerprint'], 'expires_at': t['expires_at']}
            or not _hex(t['transition_fingerprint'])
        ):
            return None
        if _time(t['expires_at']) is None or expires != _time(t['expires_at']) or not _hex(obj['target_authority_ref']):
            return None
        intent = decode_attempt_intent(canonical_statement(obj['attempt_intent']))
        if intent is None or (
            intent.request_fingerprint != scope['request_fingerprint']
            or intent.measurement_fingerprint != scope['measurement_fingerprint']
            or intent.preparation_fingerprint != a['preparation_fingerprint']
            or intent.transition_fingerprint != t['transition_fingerprint']
            or intent.target_authority_ref != obj['target_authority_ref']
            or intent.freshness_expires_at != expires
            or now >= intent.not_after
        ):
            return None
        value = DecisionProjection(
            obj['appointment'], p.project, nonce, scope, a, t, obj['target_authority_ref'], measured, expires, intent
        )
        return value if encode_projection(value) == raw else None
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def project_current_decisions(
    p: PrincipalAppointment,
    ledger: RemoteRuntimeLedger,
    prepared: RemoteRuntimePreparation,
    review: RemoteCredentialTransitionReview,
    scope: dict,
    *,
    nonce: str,
    now: datetime,
) -> DecisionProjection | None:
    try:
        if (
            not valid_scope(scope)
            or type(ledger) is not RemoteRuntimeLedger
            or type(prepared) is not RemoteRuntimePreparation
            or type(review) is not RemoteCredentialTransitionReview
            or type(prepared.measurement) is not RuntimeMeasurementEvidence
        ):
            return None
        if any(
            (
                ledger.runtime_activation_authorized,
                ledger.execution_authorized,
                ledger.mutation_authorized,
                prepared.runtime_activation_authorized,
                prepared.execution_authorized,
                prepared.mutation_authorized,
                review.execution_authorized,
                review.mutation_authorized,
            )
        ):
            return None
        measurement = prepared.measurement
        if (
            ledger.intent.connection_id != p.connection_id
            or ledger.request.get('request_fingerprint') != scope['request_fingerprint']
            or ledger.acknowledgement.get('request_fingerprint') != scope['request_fingerprint']
            or measurement.fingerprint != scope['measurement_fingerprint']
            or review.preparation_fingerprint != prepared.fingerprint
            or len(prepared.targets) != 3
            or len(review.members) != 3
            or {(int(t.alias.removeprefix('kaori-')), t.asset_id) for t in prepared.targets}
            != {(m.assignment_id, m.asset_id) for m in review.members}
            or not measurement.measured_at
            <= now
            < review.expires_at
            <= min(prepared.expires_at, ledger.expires_at, measurement.expires_at)
        ):
            return None
        maker = ledger.intent.actor_id
        checker = ledger.acknowledgement['acknowledged_by']
        common = _common(p, scope, maker, checker, prepared.fingerprint)
        ts = transition_selector(
            review,
            connection_id=p.connection_id,
            maker_id=maker,
            checker_id=checker,
            request_fingerprint=scope['request_fingerprint'],
            worker_identity=scope['worker_identity'],
            runtime_identity=scope['runtime_identity'],
        )
        if ts is None:
            return None
        target_ref = sha256(
            canonical_statement(
                {
                    'schema': 'kaori.automation.runtime_decision_target.v1',
                    'appointment': appointment_fingerprint(p),
                    'request': ledger.request,
                    'acknowledgement': ledger.acknowledgement,
                    'measurement': measurement.fingerprint,
                    'preparation': prepared.fingerprint,
                    'transition': review.fingerprint,
                }
            )
        ).hexdigest()
        intent = build_attempt_intent(
            measurement,
            request_fingerprint=scope['request_fingerprint'],
            preparation_fingerprint=prepared.fingerprint,
            transition_fingerprint=review.fingerprint,
            target_authority_ref=target_ref,
            freshness_expires_at=review.expires_at,
            authority_not_after=min(ledger.expires_at, *(member.expires_at for member in review.members)),
            now=now,
        )
        if intent is None:
            return None
        result = DecisionProjection(
            appointment_fingerprint(p),
            p.project,
            nonce,
            scope,
            {**common, 'measurement_fingerprint': measurement.fingerprint},
            ts,
            target_ref,
            measurement.measured_at,
            review.expires_at,
            intent,
        )
        return decode_projection(encode_projection(result), p, scope, nonce=nonce, now=now)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def read_bound_decisions(
    *,
    p: PrincipalAppointment,
    verified_native: tuple[str, str, bytes, bytes],
    scope: dict,
    nonce: str,
    statement: bytes,
    signature: bytes,
    expected_predecessor: RemoteRuntimeLedger | None = None,
    on_refusal: Callable[[ProjectionOwnerStage], None] | None = None,
) -> bytes | None:
    failure = None

    def mark(stage: ProjectionOwnerStage) -> None:
        nonlocal failure
        failure = stage

    def refuse(stage: ProjectionOwnerStage) -> None:
        if on_refusal is not None:
            on_refusal(stage)
        return None

    try:

        def read_appointment():
            return read_protected_appointment(
                project=p.project, cluster=p.cluster, connection_id=p.connection_id, verified_native=verified_native
            )

        def authorized():
            return read_appointment() == p and verify_role_proof(
                p,
                statement,
                signature,
                role='reviewer',
                operation='read-decisions',
                content_ref=decision_read_ref(p, scope),
                nonce=nonce,
                now=datetime.now(UTC),
            )

        if not authorized():
            return refuse(ProjectionOwnerStage.PROOF)
        session = db.session()
        if session.in_transaction() or session.new or session.dirty or session.deleted:
            return refuse(ProjectionOwnerStage.TRANSACTION)
        try:
            begin_security_review_transaction()
            ack_scope = _discover_runtime_ledger_scope(connection_id=p.connection_id)
            if ack_scope is None or ack_scope['request_fingerprint'] != scope['request_fingerprint']:
                return refuse(ProjectionOwnerStage.REQUEST)

            def snapshot():
                # Each pass independently locks and requalifies the full
                # request/ack, three targets, signed measurement and six grant
                # revisions. Never accept externally supplied prepared state.
                current = _read_preparation_pass(
                    ack_scope,
                    worker_identity=scope['worker_identity'],
                    runtime_identity=scope['runtime_identity'],
                    on_refusal=mark,
                )
                if current is None:
                    if failure is None:
                        mark(ProjectionOwnerStage.PREPARATION)
                    return None
                locked_scope, ledger, prepared = current
                if expected_predecessor is not None and ledger != expected_predecessor:
                    mark(ProjectionOwnerStage.PREDECESSOR)
                    return None
                review = _review_prepared_replacement_pass(
                    prepared,
                    connection_id=p.connection_id,
                    maker_id=ledger.intent.actor_id,
                    checker_id=ledger.acknowledgement['acknowledged_by'],
                    _scope=locked_scope,
                )
                if review is None:
                    mark(ProjectionOwnerStage.REPLACEMENT)
                    return None
                return current, review

            first = snapshot()
            if first is None:
                return refuse(failure or ProjectionOwnerStage.PREPARATION)
            if not authorized():
                return refuse(ProjectionOwnerStage.PROOF)
            final = snapshot()
            if final is None:
                return refuse(failure or ProjectionOwnerStage.READBACK)
            if final != first:
                return refuse(ProjectionOwnerStage.READBACK)
            if not authorized():
                return refuse(ProjectionOwnerStage.PROOF)
            (_, ledger, prepared), review = final
            result = project_current_decisions(p, ledger, prepared, review, scope, nonce=nonce, now=datetime.now(UTC))
            return encode_projection(result) if result else refuse(ProjectionOwnerStage.FINAL)
        finally:
            session.rollback()
    except Exception:
        return refuse(ProjectionOwnerStage.UNEXPECTED)
