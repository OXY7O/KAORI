"""Current locked preparation scope, not an admitted runtime (#5562).

Preserve the source-only connection and request fingerprint domains.
No source acceptance, enablement, provider access, dispatch or mutation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, TypedDict

from sqlalchemy import select, text

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation import remote_activation_request as activation
from app.infrastructure_automation.remote_activation_request import (
    _selector,
    _time,
    review_current_activation_snapshot,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_preflight_target import (
    SourceOnlyActivationIntent,
    _SourceOnlyRuntimeScope,
)
from app.infrastructure_automation.remote_runtime_measurement import (
    RuntimeMeasurementEvidence,
    _read_locked_measurement,
)
from app.models.audit import AuditEvent


class _AcknowledgementScope(TypedDict):
    connection_id: int
    maker_id: int
    checker_id: int
    request_fingerprint: str


@dataclass(frozen=True, slots=True, repr=False)
class RemoteRuntimePreparation:
    fingerprint: str
    targets: tuple[RemoteFactsTarget, ...]
    measurement: RuntimeMeasurementEvidence
    expires_at: datetime
    runtime_activation_authorized: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class RemoteRuntimeLedger:
    """Redacted, current source-only request/ack for an independent producer.

    This is not the enabled target, a measurement, a delivery authorization,
    or a permit. The authenticated deployment caller owns the transaction and
    must independently qualify the observer, provenance and custody ports.
    """

    intent: SourceOnlyActivationIntent
    request: dict[str, Any]
    acknowledgement: dict[str, Any]
    expires_at: datetime
    runtime_activation_authorized: bool = field(default=False, init=False)
    execution_authorized: bool = field(default=False, init=False)
    mutation_authorized: bool = field(default=False, init=False)


def _qualified_transaction() -> bool:
    session = db.session()
    return bool(
        session.in_transaction()
        and not session.new
        and not session.dirty
        and not session.deleted
        and session.get_bind().dialect.name == 'postgresql'
        and session.execute(text('SHOW transaction_isolation')).scalar_one() == 'read committed'
    )


def _read_current_ledger(
    ack_scope: _AcknowledgementScope, *, now: datetime
) -> tuple[_SourceOnlyRuntimeScope, RemoteRuntimeLedger] | None:
    connection_id, maker_id, checker_id, request_fingerprint = (
        ack_scope['connection_id'],
        ack_scope['maker_id'],
        ack_scope['checker_id'],
        ack_scope['request_fingerprint'],
    )
    # The composite reader owns the existing actor locking order and
    # derives the same complete scope exactly once per locked pass.
    snapshot = review_current_activation_snapshot(**ack_scope, now=now)
    if snapshot is None:
        return None
    scope, request, ack = snapshot
    if (
        request.get('request_fingerprint') != request_fingerprint
        or ack.get('request_fingerprint') != request_fingerprint
        or ack.get('connection_id') != connection_id
        or ack.get('requested_by') != maker_id
        or ack.get('acknowledged_by') != checker_id
        or any(request.get(key) != value for key, value in _selector(scope.intent).items())
    ):
        return None
    _qualified_targets(scope.targets)
    request_deadline = _time(request.get('expires_at'))
    ack_deadline = _time(ack.get('expires_at'))
    if request_deadline is None or ack_deadline is None:
        return None
    deadline = min(request_deadline, ack_deadline, scope.intent.expires_at)
    if deadline <= now:
        return None
    # Source-only review calculates a moving now + 15 minute upper bound.
    # Bind its intent to the already committed request/ack window, never extending
    # either deadline or the underlying evidence. Repeated reads can then compare
    # the entire locked scope without treating elapsed time as evidence drift.
    intent = replace(scope.intent, expires_at=deadline)
    scope = replace(scope, intent=intent)
    return scope, RemoteRuntimeLedger(intent, dict(request), dict(ack), deadline)


def resolve_current_runtime_ledger(
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
) -> RemoteRuntimeLedger | None:
    """Read the existing locked ledger before any measurement is available.

    Only the independently authenticated deployment-side adapter may supply
    these selectors. No browser route, generic query, signer or host target
    is exposed. Re-read all prerequisites under the existing lock order.
    """
    try:
        if not _qualified_transaction():
            return None
        ack_scope: _AcknowledgementScope = {
            'connection_id': connection_id,
            'maker_id': maker_id,
            'checker_id': checker_id,
            'request_fingerprint': request_fingerprint,
        }
        first = _read_current_ledger(ack_scope, now=datetime.now(UTC))
        if first is None:
            return None
        final = _read_current_ledger(ack_scope, now=datetime.now(UTC))
        if final is None or final != first or final[1].expires_at <= datetime.now(UTC):
            return None
        return final[1]
    except Exception:
        return None


def _discover_runtime_ledger_scope(*, connection_id: int) -> _AcknowledgementScope | None:
    """Discover selectors only; the caller must qualify all canonical locks.

    Only a protected deployment reader may call this for its registered
    connection. Preliminary lookups do not lock ahead of the existing actor
    lock order, and cannot substitute for canonical request/ack qualification.
    """
    try:
        if type(connection_id) is not int or connection_id <= 0 or not _qualified_transaction():
            return None

        def latest(target_type: str):
            return db.session.execute(
                select(AuditEvent.actor_user_id, AuditEvent.action, AuditEvent.metadata_json)
                .where(AuditEvent.target_type == target_type, AuditEvent.target_id == str(connection_id))
                .order_by(AuditEvent.id.desc())
                .limit(1)
            ).one_or_none()

        request, ack = latest(activation._TARGET), latest(activation._ACK_TARGET)
        if (
            request is None
            or ack is None
            or request.action != activation._ACTION
            or ack.action != activation._ACK_ACTION
            or type(request.actor_user_id) is not int
            or type(ack.actor_user_id) is not int
            or request.actor_user_id <= 0
            or ack.actor_user_id <= 0
            or request.actor_user_id == ack.actor_user_id
            or type(request.metadata_json) is not dict
            or type(ack.metadata_json) is not dict
        ):
            return None
        fingerprint = request.metadata_json.get('request_fingerprint')
        if (
            type(fingerprint) is not str
            or len(fingerprint) != 64
            or ack.metadata_json.get('request_fingerprint') != fingerprint
        ):
            return None
        return {
            'connection_id': connection_id,
            'maker_id': request.actor_user_id,
            'checker_id': ack.actor_user_id,
            'request_fingerprint': fingerprint,
        }
    except Exception:
        return None


def discover_current_runtime_ledger(*, connection_id: int) -> RemoteRuntimeLedger | None:
    """Resolve a current committed ledger using the existing exact two-pass locks."""
    scope = _discover_runtime_ledger_scope(connection_id=connection_id)
    return None if scope is None else resolve_current_runtime_ledger(**scope)


def resolve_current_runtime_preparation(
    *,
    connection_id: int,
    maker_id: int,
    checker_id: int,
    request_fingerprint: str,
    worker_identity: str,
    runtime_identity: str,
) -> RemoteRuntimePreparation | None:
    """Resolve preparation only in a caller-owned canonical transaction.

    Caller supplies trusted deployment identities, not broker/browser values.
    The canonical acknowledgement reader owns the existing actor/target
    locking order. Independent source acceptance and a separately reviewed
    admitted runtime transition are still mandatory; this is not a permit.
    """
    try:
        if not _qualified_transaction():
            return None
        ack_scope: _AcknowledgementScope = {
            'connection_id': connection_id,
            'maker_id': maker_id,
            'checker_id': checker_id,
            'request_fingerprint': request_fingerprint,
        }
        first = _read_current_ledger(ack_scope, now=datetime.now(UTC))
        if first is None:
            return None
        scope, ledger = first
        targets_by_alias = _qualified_targets(scope.targets)
        targets = tuple(targets_by_alias[alias] for alias in sorted(targets_by_alias))
        # Each preparation pass already independently qualifies its complete
        # locked ledger. Verify the signed receipt against that exact pass.
        # Do not nest another pair of full ledger evaluations inside each pass.
        measurement = _read_locked_measurement(
            request=ledger.request,
            ack=ledger.acknowledgement,
            **ack_scope,
            worker_identity=worker_identity,
            runtime_identity=runtime_identity,
            now=datetime.now(UTC),
        )
        if measurement is None:
            return None
        final = _read_current_ledger(ack_scope, now=datetime.now(UTC))
        if final is None or final != first:
            return None
        _, final_ledger = final
        final_measurement = _read_locked_measurement(
            request=final_ledger.request,
            ack=final_ledger.acknowledgement,
            **ack_scope,
            worker_identity=worker_identity,
            runtime_identity=runtime_identity,
            now=datetime.now(UTC),
        )
        if final_measurement != measurement:
            return None
        expires = min(ledger.expires_at, measurement.expires_at)
        if expires <= datetime.now(UTC):
            return None
        fingerprint = sha256(
            canonical_statement(
                {
                    'schema': 'kaori.automation.remote_runtime_preparation.v1',
                    'request_fingerprint': request_fingerprint,
                    'acknowledgement_fingerprint': ledger.acknowledgement['acknowledgement_fingerprint'],
                    'source_only_access_fingerprint': ledger.intent.access_fingerprint,
                    'measurement_fingerprint': measurement.fingerprint,
                    'targets': [asdict(target) for target in targets],
                }
            )
        ).hexdigest()
        return RemoteRuntimePreparation(fingerprint, targets, measurement, expires)
    except Exception:
        return None
