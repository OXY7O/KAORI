"""Separate v4 user request and independent decision, not facts-v1 approval.

Only a protected authenticated domain caller may stage these receipts under
the current canonical target transaction. The receipt never activates a
connection, reads material, creates a worker or authorizes mutation. No
public route or native dispatch is registered by this module.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, text

from app.access.scope_policy import lock_explicit_permissions
from app.extensions.db import db
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_context import (
    CombinedTechnicalContextSnapshot,
    combined_target_authority_ref,
    read_combined_technical_context,
)
from app.infrastructure_automation.remote_combined_technical_source import CombinedTechnicalSourceReview
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_technical_context import TechnicalDnsRequirement
from app.infrastructure_automation.remote_technical_result_binding import technical_targets_fingerprint
from app.infrastructure_automation.security_review import LOCAL_SUPER_CHECKER_PERMISSIONS, is_local_super_checker
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from app.models.user import User
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.jobs.service import acquire_resource_admission_locks

_REQUEST_TARGET = 'automation_combined_technical_request'
_REQUEST_ACTION = 'automation.combined.technical_requested'
_DECISION_TARGET = 'automation_combined_technical_decision'
_DECISION_ACTION = 'automation.combined.technical_acknowledged'
_REVOKE_ACTION = 'automation.combined.technical_withdrawn'
_OPERATION = 'automation_kubespray_combined_technical_preflight'
_FLAGS = {'execution_authorized': False, 'mutation_authorized': False, 'runtime_activation_authorized': False}
_PERMISSIONS = {'integrations.manage', 'inventory.view', 'jobs.execute', 'secrets_pki.view', CREDENTIAL_USE_PERMISSION}
_MAX_WINDOW = timedelta(minutes=15)
_REQUEST_FIELDS = {
    'schema_version',
    'status',
    'operation',
    'connection_id',
    'actor_id',
    'source_revision',
    'source_review_fingerprint',
    'target_review_fingerprint',
    'host_registry_fingerprint',
    'host_access_fingerprint',
    'inventory_store_binding',
    'execution_environment_digest',
    'targets_fingerprint',
    'job_public_id',
    'attempt_nonce',
    'issued_at',
    'expires_at',
    'request_fingerprint',
    *_FLAGS,
}


@dataclass(frozen=True, slots=True, repr=False)
class CombinedRequest:
    connection_id: int
    actor_id: int
    job_public_id: str
    attempt_nonce: str
    request_fingerprint: str
    issued_at: datetime
    expires_at: datetime
    context_fingerprint: str


@dataclass(frozen=True, slots=True, repr=False)
class CombinedRequestDecision:
    request: CombinedRequest
    checker_id: int
    acknowledgement_fingerprint: str
    acknowledged_at: datetime
    expires_at: datetime


def _deny() -> ValueError:
    return ValueError('Combined technical request or decision unavailable')


def _transaction():
    s = db.session()
    return (
        s.in_transaction()
        and not s.new
        and not s.dirty
        and not s.deleted
        and s.get_bind().dialect.name == 'postgresql'
        and s.execute(text('SHOW transaction_isolation')).scalar_one() == 'read committed'
    )


def _actor(value: object) -> bool:
    return type(value) is int and value > 0


def _utc(value):
    return type(value) is datetime and value.utcoffset() == timedelta(0)


def _eligible_maker(actor_id: int) -> bool:
    return _actor(actor_id) and lock_explicit_permissions(actor_id, _PERMISSIONS)


def _eligible_checker(checker_id: int) -> bool:
    if not _actor(checker_id) or not lock_explicit_permissions(checker_id, set(LOCAL_SUPER_CHECKER_PERMISSIONS)):
        return False
    # Permission admission already locks the user's active role and every
    # required membership. Lock only User here: its joined nullable role
    # relationship cannot be included in PostgreSQL's unqualified FOR UPDATE.
    user = db.session.execute(
        select(User).where(User.id == checker_id).with_for_update(of=User).execution_options(populate_existing=True)
    ).scalar_one_or_none()
    return is_local_super_checker(user)


def _scope(source, target, *, actor_id):
    if (
        type(source) is not CombinedTechnicalSourceReview
        or type(target) is not CombinedTechnicalContextSnapshot
        or not _actor(actor_id)
        or not _actor(target.context.connection_id)
        or source.revision != target.source_revision
        or not _digest(source.fingerprint)
        or not _digest(target.context_fingerprint)
        or target.context.fingerprint(target.targets) != target.context_fingerprint
        or target.context.target_authority_ref
        != combined_target_authority_ref(
            actor_id=actor_id,
            connection_id=target.context.connection_id,
            source_review_fingerprint=source.fingerprint,
            inventory_source_revision=target.inventory_source_revision,
            inventory_store_binding=target.context.inventory_store_binding,
            host_registry_fingerprint=target.context.host_registry_fingerprint,
            access_prerequisite_fingerprint=target.context.host_access_fingerprint,
            targets=target.targets,
            execution_environment_digest=target.execution_environment_digest,
        )
        or source.execution_authorized is not False
        or source.mutation_authorized is not False
        or target.execution_authorized is not False
        or target.mutation_authorized is not False
    ):
        raise _deny()
    return {
        'operation': _OPERATION,
        'connection_id': target.context.connection_id,
        'actor_id': actor_id,
        'source_revision': source.revision,
        'source_review_fingerprint': source.fingerprint,
        'target_review_fingerprint': target.context_fingerprint,
        'host_registry_fingerprint': target.context.host_registry_fingerprint,
        'host_access_fingerprint': target.context.host_access_fingerprint,
        'inventory_store_binding': target.context.inventory_store_binding,
        'execution_environment_digest': target.execution_environment_digest,
        'targets_fingerprint': technical_targets_fingerprint(target.targets),
    }


def _request_record(source, target, *, actor_id, job_public_id, attempt_nonce, issued_at, expires_at):
    if (
        type(job_public_id) is not str
        or str(UUID(job_public_id)) != job_public_id
        or not _digest(attempt_nonce)
        or not _utc(issued_at)
        or not _utc(expires_at)
        or not issued_at < expires_at <= min(target.expires_at, issued_at + _MAX_WINDOW)
    ):
        raise _deny()
    record = {
        'schema_version': 1,
        'status': 'pending_combined_read_only_review',
        **_scope(source, target, actor_id=actor_id),
        'job_public_id': job_public_id,
        'attempt_nonce': attempt_nonce,
        'issued_at': issued_at.isoformat(),
        'expires_at': expires_at.isoformat(),
        **_FLAGS,
    }
    return {**record, 'request_fingerprint': payload_fingerprint(record)}


def _latest(target_type, connection_id):
    return db.session.execute(
        select(AuditEvent)
        .where(AuditEvent.target_type == target_type, AuditEvent.target_id == str(connection_id))
        .order_by(AuditEvent.id.desc())
        .limit(1)
        .with_for_update(of=AuditEvent)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _historical(row, connection_id):
    if row is None or row.action != _REQUEST_ACTION or type(row.metadata_json) is not dict:
        return None
    record = row.metadata_json
    body = {k: v for k, v in record.items() if k != 'request_fingerprint'}
    if (
        set(record) != _REQUEST_FIELDS
        or record.get('request_fingerprint') != payload_fingerprint(body)
        or record.get('connection_id') != connection_id
        or record.get('actor_id') != row.actor_user_id
        or record.get('operation') != _OPERATION
        or record.get('status') != 'pending_combined_read_only_review'
        or any(record.get(k) is not False for k in _FLAGS)
        or type(record.get('schema_version')) is not int
        or record['schema_version'] != 1
    ):
        return None
    issued, expires = _timestamp(record['issued_at']), _timestamp(record['expires_at'])
    if not timedelta(0) < expires - issued <= _MAX_WINDOW:
        return None
    if (
        not _actor(row.actor_user_id)
        or not _digest(record['target_review_fingerprint'])
        or not _digest(record['attempt_nonce'])
    ):
        return None
    if str(UUID(record['job_public_id'])) != record['job_public_id']:
        return None
    return CombinedRequest(
        connection_id,
        row.actor_user_id,
        record['job_public_id'],
        record['attempt_nonce'],
        record['request_fingerprint'],
        issued,
        expires,
        record['target_review_fingerprint'],
    )


def _read_request(source, target, *, actor_id, now):
    row = _latest(_REQUEST_TARGET, target.context.connection_id)
    request = _historical(row, target.context.connection_id)
    if request is None or request.actor_id != actor_id or not request.issued_at <= now < request.expires_at:
        return None
    # Reconstruct the immutable originally issued record, not new authority.
    # A current replacement may have a shorter remaining deadline.
    if target.expires_at <= now:
        return None
    original_window = replace(target, expires_at=max(target.expires_at, request.expires_at))
    expected = _request_record(
        source,
        original_window,
        actor_id=actor_id,
        job_public_id=request.job_public_id,
        attempt_nonce=request.attempt_nonce,
        issued_at=request.issued_at,
        expires_at=request.expires_at,
    )
    return request if row.metadata_json == expected else None


def _current_target(source, *, actor_id, connection_id, now, dns_policy_ref, dns_requirements):
    return read_combined_technical_context(
        actor_id=actor_id,
        connection_id=connection_id,
        now=now,
        source=source,
        dns_policy_ref=dns_policy_ref,
        dns_requirements=dns_requirements,
    )


def recorded_partial_review_state(source, target, row, job, *, actor_id, now):
    """Qualify the latest committed partial and compare exact source/target.

    Mere expiry of the user review does not invalidate its immutable result
    or justify another attempt. This is history, not current Full Preflight.
    A changed exact scope can use a new explicit review after the old window.
    """
    from app.infrastructure_automation.remote_combined_technical_posture import (
        _bound_parameters,
        review_combined_technical_posture,
    )
    from app.models.integration import IntegrationInstance

    try:
        prior = _historical(row, target.context.connection_id)
        scope = _scope(source, target, actor_id=actor_id)
        if (
            prior is None
            or prior.actor_id != actor_id
            or job is None
            or job.public_id != prior.job_public_id
            or job.status != 'partially_succeeded'
        ):
            return 'unqualified'
        # Never substitute an older result for a newer attempt.
        latest_id = db.session.execute(
            select(JobExecution.id)
            .where(
                JobExecution.integration_instance_id == prior.connection_id,
                JobExecution.operation == _OPERATION,
            )
            .order_by(JobExecution.created_at.desc(), JobExecution.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        # Caller already holds the prior job and scoped request lock. Avoid
        # taking an unrelated newer job lock merely to refuse the old result.
        if latest_id != job.id:
            return 'unqualified'
        connection = db.session.get(IntegrationInstance, prior.connection_id)
        if connection is None or review_combined_technical_posture(connection, job, now=now).state != 'partial':
            return 'unqualified'
        params = _bound_parameters(job)
        historical = row.metadata_json
        if params.get('attempt_nonce') != prior.attempt_nonce or any(params.get(k) != historical.get(k) for k in scope):
            return 'unqualified'
        return 'recorded' if all(historical[k] == v for k, v in scope.items()) else 'changed'
    except Exception:
        return 'unqualified'


def stage_combined_request(
    *,
    source: CombinedTechnicalSourceReview,
    actor_id: int,
    connection_id: int,
    now: datetime,
    dns_policy_ref: str | None = None,
    dns_requirements: tuple[TechnicalDnsRequirement, ...] = (),
    expected_target_fingerprint: str | None = None,
) -> CombinedRequest | None:
    """Stage single bounded request; idempotent current read, no automatic rerun."""
    try:
        if not _transaction() or not _eligible_maker(actor_id):
            return None
        target = _current_target(
            source,
            actor_id=actor_id,
            connection_id=connection_id,
            now=now,
            dns_policy_ref=dns_policy_ref,
            dns_requirements=dns_requirements,
        )
        if target is None or target.context.connection_id != connection_id or not _utc(now):
            return None
        if expected_target_fingerprint is not None and target.context_fingerprint != expected_target_fingerprint:
            return None
        acquire_resource_admission_locks(f'combined-technical-request:{connection_id}')
        row = _latest(_REQUEST_TARGET, connection_id)
        if row is not None:
            prior = _historical(row, connection_id)
            if prior is None:
                return None
            latest_decision = _latest(_DECISION_TARGET, connection_id)
            withdrawn = (
                latest_decision is not None
                and latest_decision.action == _REVOKE_ACTION
                and (latest_decision.metadata_json or {}).get('request_fingerprint') == prior.request_fingerprint
            )
            if now < prior.expires_at and not withdrawn:
                return _read_request(source, target, actor_id=actor_id, now=now)
            job = db.session.execute(
                select(JobExecution)
                .where(JobExecution.public_id == prior.job_public_id)
                .with_for_update(of=JobExecution)
            ).scalar_one_or_none()
            if job is not None and job.status in ('queued', 'running', 'cancel_requested', 'retrying'):
                return None
            if (
                job is not None
                and job.status == 'partially_succeeded'
                and recorded_partial_review_state(source, target, row, job, actor_id=actor_id, now=now) != 'changed'
            ):
                return None
        with db.session.begin_nested():
            record = _request_record(
                source,
                target,
                actor_id=actor_id,
                job_public_id=str(uuid4()),
                attempt_nonce=secrets.token_hex(32),
                issued_at=now,
                expires_at=min(target.expires_at, now + _MAX_WINDOW),
            )
            audit = AuditEvent(
                actor_user_id=actor_id,
                target_type=_REQUEST_TARGET,
                target_id=str(connection_id),
                action=_REQUEST_ACTION,
                summary='Combined read-only technical preflight requested; no activation or mutation.',
                metadata_json=record,
            )
            db.session.add(audit)
            db.session.flush()
            fresh = _current_target(
                source,
                actor_id=actor_id,
                connection_id=connection_id,
                now=now,
                dns_policy_ref=dns_policy_ref,
                dns_requirements=dns_requirements,
            )
            if fresh is None or _scope(source, fresh, actor_id=actor_id) != _scope(source, target, actor_id=actor_id):
                raise _deny()
            result = _historical(audit, connection_id)
            if result is None or fresh.expires_at < result.expires_at:
                raise _deny()
        return result
    except Exception:
        return None


def _decision_record(request, checker_id, now):
    if (
        not _actor(checker_id)
        or checker_id == request.actor_id
        or not _utc(now)
        or not request.issued_at <= now < request.expires_at
    ):
        raise _deny()
    record = {
        'schema_version': 1,
        'operation': _OPERATION,
        'status': 'combined_read_only_review_acknowledged',
        'connection_id': request.connection_id,
        'requested_by': request.actor_id,
        'checker_id': checker_id,
        'job_public_id': request.job_public_id,
        'request_fingerprint': request.request_fingerprint,
        'acknowledged_at': now.isoformat(),
        'expires_at': request.expires_at.isoformat(),
        **_FLAGS,
    }
    return {**record, 'acknowledgement_fingerprint': payload_fingerprint(record)}


def _read_decision(request, now):
    row = _latest(_DECISION_TARGET, request.connection_id)
    if row is None or row.action != _DECISION_ACTION or type(row.metadata_json) is not dict:
        return None
    value = row.metadata_json
    checker_id = value.get('checker_id')
    if row.actor_user_id != checker_id or not _eligible_checker(checker_id):
        return None
    when = _timestamp(value['acknowledged_at'])
    if not when <= now < request.expires_at or value != _decision_record(request, checker_id, when):
        return None
    return CombinedRequestDecision(request, checker_id, value['acknowledgement_fingerprint'], when, request.expires_at)


def stage_combined_acknowledgement(
    *,
    source: CombinedTechnicalSourceReview,
    actor_id: int,
    checker_id: int,
    connection_id: int,
    expected_request_fingerprint: str,
    now: datetime,
    dns_policy_ref: str | None = None,
    dns_requirements: tuple[TechnicalDnsRequirement, ...] = (),
) -> CombinedRequestDecision | None:
    """Independent current user decision, not an attempt or execution permit."""
    try:
        if not _transaction() or checker_id == actor_id or not _eligible_maker(actor_id):
            return None
        target = _current_target(
            source,
            actor_id=actor_id,
            connection_id=connection_id,
            now=now,
            dns_policy_ref=dns_policy_ref,
            dns_requirements=dns_requirements,
        )
        if target is None:
            return None
        acquire_resource_admission_locks(f'combined-technical-request:{connection_id}')
        request = _read_request(source, target, actor_id=actor_id, now=now)
        if (
            request is None
            or request.request_fingerprint != expected_request_fingerprint
            or request.expires_at > target.expires_at
        ):
            return None
        last = _latest(_DECISION_TARGET, connection_id)
        if not _eligible_checker(checker_id):
            return None
        if last is not None and (last.metadata_json or {}).get('request_fingerprint') == request.request_fingerprint:
            existing = _read_decision(request, now)
            return existing if existing is not None and existing.checker_id == checker_id else None
        with db.session.begin_nested():
            record = _decision_record(request, checker_id, now)
            db.session.add(
                AuditEvent(
                    actor_user_id=checker_id,
                    target_type=_DECISION_TARGET,
                    target_id=str(connection_id),
                    action=_DECISION_ACTION,
                    summary='Independent combined read-only review acknowledged; no activation or mutation.',
                    metadata_json=record,
                )
            )
            db.session.flush()
            fresh = _current_target(
                source,
                actor_id=actor_id,
                connection_id=connection_id,
                now=now,
                dns_policy_ref=dns_policy_ref,
                dns_requirements=dns_requirements,
            )
            if fresh is None or _read_request(source, fresh, actor_id=actor_id, now=now) != request:
                raise _deny()
            decision = _read_decision(request, now)
            if decision is None or decision.checker_id != checker_id:
                raise _deny()
        return decision
    except Exception:
        return None


def current_combined_request_decision(
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    *,
    source: CombinedTechnicalSourceReview,
    target: CombinedTechnicalContextSnapshot,
    checker_id: int,
    now: datetime,
) -> CombinedRequestDecision | None:
    """Read from the exact current canonical locked target and immutable user decision."""
    try:
        if not _transaction() or not _eligible_maker(binding.actor_id):
            return None
        scope = _scope(source, target, actor_id=binding.actor_id)
        params = binding.parameters()
        if target.targets != targets or any(scope[k] != params[k] for k in scope):
            return None
        request = _read_request(source, target, actor_id=binding.actor_id, now=now)
        if request is None or (request.job_public_id, request.attempt_nonce) != (
            binding.job_public_id,
            binding.attempt_nonce,
        ):
            return None
        decision = _read_decision(request, now)
        return decision if decision is not None and decision.checker_id == checker_id else None
    except Exception:
        return None


def current_native_combined_request(
    *,
    source: CombinedTechnicalSourceReview,
    connection_id: int,
    expected_request_fingerprint: str,
    now: datetime,
) -> tuple[CombinedRequestDecision, CombinedTechnicalContextSnapshot] | None:
    """Read exact independently acknowledged request before measurement exists.

    Discover the actor from the immutable current audit row, then acquire
    normal permission/target locks and re-read the locked exact request.
    The caller cannot choose maker/checker, DNS endpoints or target members.
    DNS policy, if present, is independently read from the protected provider mount.
    """
    try:
        if (
            not _transaction()
            or not _actor(connection_id)
            or not _digest(expected_request_fingerprint)
            or not _utc(now)
        ):
            return None
        # Discovery is not authority. Use the same lock order as request and
        # acknowledgement writers, then compare the exact locked record.
        row = db.session.execute(
            select(AuditEvent)
            .where(AuditEvent.target_type == _REQUEST_TARGET, AuditEvent.target_id == str(connection_id))
            .order_by(AuditEvent.id.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        discovered = _historical(row, connection_id)
        if (
            discovered is None
            or discovered.request_fingerprint != expected_request_fingerprint
            or not _eligible_maker(discovered.actor_id)
        ):
            return None
        target = _current_target(
            source,
            actor_id=discovered.actor_id,
            connection_id=connection_id,
            now=now,
            dns_policy_ref=None,
            dns_requirements=(),
        )
        if target is None or target.context.connection_id != connection_id or target.expires_at <= now:
            return None
        acquire_resource_admission_locks(f'combined-technical-request:{connection_id}')
        request = _read_request(source, target, actor_id=discovered.actor_id, now=now)
        if request is None or request != discovered or request.expires_at > target.expires_at:
            return None
        decision = _read_decision(request, now)
        return (decision, target) if decision is not None else None
    except Exception:
        return None


def stage_combined_withdrawal(
    *,
    source: CombinedTechnicalSourceReview,
    actor_id: int,
    connection_id: int,
    decision_actor_id: int,
    expected_request_fingerprint: str,
    now: datetime,
    dns_policy_ref: str | None = None,
    dns_requirements: tuple[TechnicalDnsRequirement, ...] = (),
) -> bool:
    """Explicitly withdraw current review. No automatic retry or grant restoration."""
    try:
        if not _transaction() or not _eligible_maker(actor_id):
            return False
        target = _current_target(
            source,
            actor_id=actor_id,
            connection_id=connection_id,
            now=now,
            dns_policy_ref=dns_policy_ref,
            dns_requirements=dns_requirements,
        )
        if target is None:
            return False
        acquire_resource_admission_locks(f'combined-technical-request:{connection_id}')
        request = _read_request(source, target, actor_id=actor_id, now=now)
        if request is None or request.request_fingerprint != expected_request_fingerprint:
            return False
        decision = _read_decision(request, now)
        if decision is None or decision_actor_id not in (actor_id, decision.checker_id):
            return False
        with db.session.begin_nested():
            record = {
                'schema_version': 1,
                'operation': _OPERATION,
                'status': 'combined_read_only_review_withdrawn',
                'connection_id': connection_id,
                'requested_by': actor_id,
                'checker_id': decision.checker_id,
                'request_fingerprint': request.request_fingerprint,
                'acknowledgement_fingerprint': decision.acknowledgement_fingerprint,
                'job_public_id': request.job_public_id,
                'withdrawn_by': decision_actor_id,
                'withdrawn_at': now.isoformat(),
                **_FLAGS,
            }
            db.session.add(
                AuditEvent(
                    actor_user_id=decision_actor_id,
                    target_type=_DECISION_TARGET,
                    target_id=str(connection_id),
                    action=_REVOKE_ACTION,
                    summary='Combined technical review withdrawn; no grant restoration or execution.',
                    metadata_json=record,
                )
            )
            db.session.flush()
            if _read_decision(request, now) is not None:
                raise _deny()
        return True
    except Exception:
        return False
