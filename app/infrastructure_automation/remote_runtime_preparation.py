"""Current locked preparation scope, not an admitted runtime (#5562).

Preserve the source-only connection and request fingerprint domains.
No source acceptance, enablement, provider access, dispatch or mutation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import TypedDict

from sqlalchemy import text

from app.extensions.db import db
from app.infrastructure_automation.remote_activation_request import (
    _selector,
    _time,
    review_current_activation_acknowledgement,
    review_current_activation_request,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_preflight_target import _review_source_only_runtime_scope
from app.infrastructure_automation.remote_runtime_measurement import (
    RuntimeMeasurementEvidence,
    resolve_remote_runtime_measurement,
)
from app.integrations.secrets_management.secrets_pki.providers.credential_version_proof import canonical_statement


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
        session = db.session()
        if (
            not session.in_transaction()
            or session.new
            or session.dirty
            or session.deleted
            or session.get_bind().dialect.name != 'postgresql'
            or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
        ):
            return None
        now = datetime.now(UTC)
        ack_scope: _AcknowledgementScope = {
            'connection_id': connection_id,
            'maker_id': maker_id,
            'checker_id': checker_id,
            'request_fingerprint': request_fingerprint,
        }
        ack = review_current_activation_acknowledgement(**ack_scope, now=now)
        request = review_current_activation_request(connection_id=connection_id, actor_id=maker_id, now=now)
        scope = _review_source_only_runtime_scope(connection_id=connection_id, actor_id=maker_id, now=now)
        if ack is None or request is None or scope is None:
            return None
        if (
            request.get('request_fingerprint') != request_fingerprint
            or ack.get('request_fingerprint') != request_fingerprint
            or any(request.get(key) != value for key, value in _selector(scope.intent).items())
        ):
            return None
        targets_by_alias = _qualified_targets(scope.targets)
        targets = tuple(targets_by_alias[alias] for alias in sorted(targets_by_alias))
        measurement = resolve_remote_runtime_measurement(
            **ack_scope,
            worker_identity=worker_identity,
            runtime_identity=runtime_identity,
            now=datetime.now(UTC),
        )
        deadline = _time(request.get('expires_at'))
        if measurement is None or deadline is None:
            return None
        final_now = datetime.now(UTC)
        final_ack = review_current_activation_acknowledgement(**ack_scope, now=final_now)
        final_request = review_current_activation_request(connection_id=connection_id, actor_id=maker_id, now=final_now)
        final_scope = _review_source_only_runtime_scope(connection_id=connection_id, actor_id=maker_id, now=final_now)
        if (
            final_ack != ack
            or final_request != request
            or final_scope is None
            or _selector(final_scope.intent) != _selector(scope.intent)
            or final_scope.targets != scope.targets
        ):
            return None
        final_measurement = resolve_remote_runtime_measurement(
            **ack_scope,
            worker_identity=worker_identity,
            runtime_identity=runtime_identity,
            now=datetime.now(UTC),
        )
        if final_measurement != measurement:
            return None
        expires = min(deadline, final_scope.intent.expires_at, measurement.expires_at)
        if expires <= datetime.now(UTC):
            return None
        fingerprint = sha256(
            canonical_statement(
                {
                    'schema': 'kaori.automation.remote_runtime_preparation.v1',
                    'request_fingerprint': request_fingerprint,
                    'acknowledgement_fingerprint': ack['acknowledgement_fingerprint'],
                    'source_only_access_fingerprint': scope.intent.access_fingerprint,
                    'measurement_fingerprint': measurement.fingerprint,
                    'targets': [asdict(target) for target in targets],
                }
            )
        ).hexdigest()
        return RemoteRuntimePreparation(fingerprint, targets, measurement, expires)
    except Exception:
        return None
