"""Transactional one-use boundary for read-only worker admission (#4799).

No caller is registered for live activation. This stages audit evidence in
a caller-owned transaction; it cannot enable a connection or dispatch SSH.
"""

from datetime import UTC, datetime
from typing import Unpack

from sqlalchemy import select, text

from app.extensions.db import db
from app.infrastructure_automation.remote_activation_request import _ACTION, _latest_request
from app.infrastructure_automation.remote_facts_preparation_context import _BoundFactsPreparation
from app.infrastructure_automation.remote_runtime_admission import (
    RemoteRuntimeAdmissionEvidence,
    _Scope,
    read_current_remote_runtime_admission,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.audit import AuditEvent
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.jobs.serialization import to_json_compatible

_USE_TARGET = 'automation_remote_runtime_admission_use'
_USE_ACTION = 'automation.remote.runtime_admission_use_staged'


def _stage_runtime_admission_use(
    *,
    expected_evidence: RemoteRuntimeAdmissionEvidence | None = None,
    _bound: _BoundFactsPreparation | None = None,
    **scope: Unpack[_Scope],
) -> str | None:
    """Stage a non-authorizing marker at most once per canonical request.

    Only a future admitted domain owner may commit the marker atomically
    with the exact worker attempt. This function never commits, and denial
    leaves no staged audit row. Read Committed plus the request row lock
    orders concurrent attempts before they query for a previous marker.
    """
    try:
        admission_reader = _bound.read_admission if _bound is not None else read_current_remote_runtime_admission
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
        evidence = admission_reader(**scope)
        if (
            evidence is None
            or not _digest(evidence.fingerprint)
            or (expected_evidence is not None and evidence != expected_evidence)
        ):
            return None
        request = _latest_request(scope['connection_id'])
        fingerprint = scope['request_fingerprint']
        if (
            request is None
            or request.action != _ACTION
            or request.actor_user_id != scope['maker_id']
            or not isinstance(request.metadata_json, dict)
            or request.metadata_json.get('request_fingerprint') != fingerprint
        ):
            return None
        already_staged = session.execute(
            select(AuditEvent.id)
            .where(AuditEvent.target_type == _USE_TARGET, AuditEvent.target_id == fingerprint)
            .limit(1)
        ).first()
        if already_staged is not None or admission_reader(**scope) != evidence:
            return None
        now = datetime.now(UTC)
        if now >= evidence.expires_at:
            return None
        material = {
            'schema_version': 1,
            'status': 'admission_use_staged',
            'connection_id': scope['connection_id'],
            'maker_id': scope['maker_id'],
            'checker_id': scope['checker_id'],
            'request_fingerprint': fingerprint,
            'admission_fingerprint': evidence.fingerprint,
            'preparation_fingerprint': evidence.preparation_fingerprint,
            'recorded_at': now.isoformat(),
            'expires_at': evidence.attempt_expires_at.isoformat(),
            'runtime_activation_authorized': False,
            'execution_authorized': False,
            'mutation_authorized': False,
        }
        if evidence.attempt_authority is not None:
            material['attempt_authority'] = to_json_compatible(evidence.attempt_authority)
        consumption = payload_fingerprint(material)
        with session.begin_nested():
            session.add(
                AuditEvent(
                    actor_user_id=scope['checker_id'],
                    target_type=_USE_TARGET,
                    target_id=fingerprint,
                    action=_USE_ACTION,
                    summary='Remote runtime admission use staged; no execution authority.',
                    metadata_json={**material, 'consumption_fingerprint': consumption},
                )
            )
            session.flush()
            if admission_reader(**scope) != evidence or datetime.now(UTC) >= evidence.expires_at:
                raise AutomationPilotDenied('Runtime admission is no longer qualified')
        return consumption
    except Exception:
        # Do not disclose runtime selectors or database failure details.
        return None
