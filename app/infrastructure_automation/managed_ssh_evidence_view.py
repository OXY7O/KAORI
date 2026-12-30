"""One action-oriented Host Access & Trust presentation; no authority change."""

from __future__ import annotations

from datetime import datetime
from hashlib import sha256

from app.access.scope_policy import lock_explicit_permissions
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.credential_evidence import (
    resolve_combined_remote_draft_credential_evidence,
    resolve_source_only_credential_evidence,
)
from app.infrastructure_automation.managed_ssh_evidence_request import (
    _REQUIRED,
    _latest,
    _selection_rows,
    request_matches,
)
from app.infrastructure_automation.managed_ssh_evidence_status import current_controller_status
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_PLAYBOOK
from app.infrastructure_automation.remote_preflight_source import REMOTE_PLAYBOOK
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.models.user import User


def _guard(*, actor_id, connection_id, selection, status):
    return sha256(
        canonical_statement(
            dict(
                schema='kaori.local.managed_ssh_ui_guard.v1',
                actor_id=actor_id,
                connection_id=connection_id,
                cohort_ref=selection.cohort_ref,
                issuer_ref=selection.issuer_evidence_ref,
                plan_ref=status['plan_ref'],
                install_ref=status['install_ref'],
            )
        )
    ).hexdigest()


def managed_ssh_view(*, connection_id: int, actor_id: int, now: datetime) -> dict:
    """No private fields are shown. A ready badge requires actual 6/6 resolution."""
    try:
        if not local_security_review_enabled() or not lock_explicit_permissions(actor_id, _REQUIRED):
            return {'state': 'unavailable'}
        actor = db.session.get(User, actor_id, populate_existing=True, with_for_update={'of': User})
        try:
            selection, rows = _selection_rows(connection_id, now)
        except Exception:
            return {'state': 'access_required'}
        if (
            actor is None
            or actor.id != selection.native.deployment.source_owner_id
            or any(p.principal_user_id != actor.id or r.requested_by_user_id != actor.id for p, _, r in rows)
        ):
            return {'state': 'unavailable'}
        proofs = []
        for policy, target, revision in rows:
            evidence = (
                resolve_combined_remote_draft_credential_evidence(policy, target, now=now)
                if target.operation_key == TECHNICAL_PLAYBOOK
                else resolve_source_only_credential_evidence(
                    policy, target, now=now, remote_candidate=target.operation_key == REMOTE_PLAYBOOK
                )
            )
            if evidence is not None and now < evidence.expires_at and evidence.expires_at >= revision.effective_until:
                proofs.append((evidence.evidence_ref, evidence.expires_at))
        if len(proofs) == 6 and len(set(proofs)) == 1:
            return {'state': 'ready', 'count': 6, 'expires_at': proofs[0][1]}
        status = current_controller_status(selection, connection_id=connection_id, now=now)
        if status is None:
            return {'state': 'unavailable'}
        previous = _latest(connection_id, lock=True)
        record = previous.metadata_json if previous is not None else None
        if isinstance(record, dict) and record.get('cohort_ref') == selection.cohort_ref:
            if (
                previous.actor_user_id == actor_id
                and status['status'] != 'attention'
                and request_matches(
                    record,
                    selection,
                    rows,
                    actor=actor,
                    connection_id=connection_id,
                    plan_ref=status['plan_ref'],
                    install_ref=status['install_ref'],
                    now=now,
                )
            ):
                return {'state': 'preparing', 'expires_at': datetime.fromisoformat(record['expires_at'])}
            return {'state': 'held'}
        if status['status'] not in ('idle', 'ready'):
            return {'state': 'unavailable'}
        return {
            'state': 'requestable',
            'guard': _guard(actor_id=actor_id, connection_id=connection_id, selection=selection, status=status),
            'cohort_ref': selection.cohort_ref,
            'plan_ref': status['plan_ref'],
            'install_ref': status['install_ref'],
        }
    except Exception:
        return {'state': 'unavailable'}
    finally:
        db.session.rollback()
