"""Locked current combined review posture for KAORI's existing preflight modal.

Only source-only request/decision records are represented. No worker dispatch,
material access, source selection, execution or automatic retry.
"""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.extensions.db import db
from app.infrastructure_automation import remote_combined_technical_request as ledger
from app.infrastructure_automation.host_enrollment import get_enrollment_connection
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.remote_combined_setup_status import (
    NativeSetupPosture,
    pre_access_setup_guidance,
    read_native_setup_status,
)
from app.infrastructure_automation.remote_combined_technical_source import review_combined_technical_source_candidate
from app.infrastructure_automation.remote_job_review import review_enabled
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.security_review import (
    AutomationSecurityReviewDenied,
    begin_security_review_transaction,
    local_security_review_enabled,
)
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from app.models.user import User
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.jobs.service import acquire_resource_admission_locks

SOURCE_PATH = Path('/run/kaori/remote-combined-technical-source')
_ACTIVE = frozenset(('queued', 'running', 'cancel_requested', 'retrying'))


@dataclass(frozen=True, slots=True, repr=False)
class CombinedReviewPosture:
    state: str
    label: str
    tone: str
    message: str
    guard: str | None = None
    expires_at: str | None = None
    may_request: bool = False
    may_acknowledge: bool = False
    may_withdraw: bool = False
    maker_id: int | None = None
    request_fingerprint: str | None = None
    execution_authorized: bool = False
    source_setup: NativeSetupPosture | None = None

    def presentation(self):
        value = asdict(self)
        value.pop('maker_id')
        value.pop('request_fingerprint')
        return value


def unavailable():
    return CombinedReviewPosture(
        'unavailable',
        'Review Unavailable',
        'blocked',
        'Current source or access evidence is unavailable. Nothing was started.',
    )


def read_combined_review_source():
    """The fixed independently installed public source only; no fallback."""
    try:
        if (
            SOURCE_PATH.resolve(strict=True) != SOURCE_PATH
            or not SOURCE_PATH.is_dir()
            or not os.statvfs(SOURCE_PATH).f_flag & os.ST_RDONLY
        ):
            return None
        return review_combined_technical_source_candidate(str(SOURCE_PATH))
    except Exception:
        return None


def _discover(connection_id):
    return db.session.execute(
        select(AuditEvent)
        .where(AuditEvent.target_type == ledger._REQUEST_TARGET, AuditEvent.target_id == str(connection_id))
        .order_by(AuditEvent.id.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _target(source, maker, connection_id, now):
    return ledger._current_target(
        source,
        actor_id=maker,
        connection_id=connection_id,
        now=now,
        dns_policy_ref=None,
        dns_requirements=(),
    )


def _withdrawn(last, request, now):
    if last is None or last.action != ledger._REVOKE_ACTION or type(last.metadata_json) is not dict:
        return False
    value = last.metadata_json
    if value.get('request_fingerprint') != request.request_fingerprint:
        return False
    # The current withdrawal must match the actual earlier exact ACK, not
    # a self-reported flag or an unrelated historical approval.
    previous = db.session.execute(
        select(AuditEvent)
        .where(
            AuditEvent.target_type == ledger._DECISION_TARGET,
            AuditEvent.target_id == str(request.connection_id),
            AuditEvent.id < last.id,
        )
        .order_by(AuditEvent.id.desc())
        .limit(1)
        .with_for_update(of=AuditEvent)
    ).scalar_one_or_none()
    if previous is None or previous.action != ledger._DECISION_ACTION or type(previous.metadata_json) is not dict:
        return False
    try:
        ack = previous.metadata_json
        checker = ack['checker_id']
        acknowledged_at = _timestamp(ack['acknowledged_at'])
        if previous.actor_user_id != checker or ack != ledger._decision_record(request, checker, acknowledged_at):
            return False
        withdrawn_at = _timestamp(value['withdrawn_at'])
        actor = value['withdrawn_by']
        return (
            acknowledged_at <= withdrawn_at < request.expires_at
            and withdrawn_at <= now
            and actor in (request.actor_id, checker)
            and last.actor_user_id == actor
            and value
            == {
                'schema_version': 1,
                'operation': ledger._OPERATION,
                'status': 'combined_read_only_review_withdrawn',
                'connection_id': request.connection_id,
                'requested_by': request.actor_id,
                'checker_id': checker,
                'request_fingerprint': request.request_fingerprint,
                'acknowledgement_fingerprint': ack['acknowledgement_fingerprint'],
                'job_public_id': request.job_public_id,
                'withdrawn_by': actor,
                'withdrawn_at': withdrawn_at.isoformat(),
                **ledger._FLAGS,
            }
        )
    except Exception:
        return False


def _ready(state, target, viewer, maker, previous=None):
    eligible = viewer == maker and target is not None
    labels = {'ready': 'Ready for Review', 'expired': 'Review Expired', 'withdrawn': 'Review Withdrawn'}
    messages = {
        'ready': 'Request a read-only technical review; no host access is authorized.',
        'expired': 'The previous review expired. Request a new review only when ready.',
        'withdrawn': 'The previous review was withdrawn. Request a new review only when ready.',
    }
    return CombinedReviewPosture(
        state,
        labels[state],
        'info' if eligible else 'unknown',
        messages[state],
        guard=target.context_fingerprint if eligible else None,
        may_request=eligible,
        maker_id=maker if eligible else None,
        request_fingerprint=previous,
    )


def _pre_access_setup(source, connection_id, now):
    # The installer status is separate from short-lived access evidence.
    # This locked Development connection correlates display only, never
    # a target, approval, review guard or operation admission.
    from app.infrastructure_automation.remote_combined_setup_pre_access import read_pre_access_setup_status
    from app.infrastructure_automation.remote_combined_technical_source import CombinedTechnicalSourceReview
    from app.models.integration import IntegrationInstance

    if type(source) is not CombinedTechnicalSourceReview:
        return pre_access_setup_guidance()
    try:
        connection = db.session.get(IntegrationInstance, connection_id, populate_existing=True, with_for_update=True)
        if (
            connection is None
            or connection.id != connection_id
            or connection.environment != 'development'
            or not is_source_only_inventory_preparation(connection)
        ):
            return pre_access_setup_guidance()
        return read_pre_access_setup_status(
            source=source,
            connection_id=connection.id,
            ee_digest=connection.metadata_json.get('execution_environment_digest'),
            now=now,
        )
    except Exception:
        return pre_access_setup_guidance()


def review_combined_request(*, source, connection_id, viewer_id, now, include_setup=False):
    """Read exact current request under existing target/resource lock order.

    The caller owns the read-committed review transaction and rolls it back.
    The discovered maker is internal, never an input supplied by a browser.
    """
    try:
        if (
            source is None
            or not ledger._transaction()
            or not ledger._actor(connection_id)
            or not ledger._actor(viewer_id)
            or not ledger._utc(now)
        ):
            return unavailable()
        row = _discover(connection_id)
        previous = ledger._historical(row, connection_id) if row is not None else None
        if row is not None and previous is None:
            return unavailable()
        maker = previous.actor_id if previous is not None else viewer_id
        if not ledger._eligible_maker(maker):
            return unavailable()
        target = _target(source, maker, connection_id, now)
        if target is not None and target.context.connection_id != connection_id:
            return unavailable()
        if target is None or target.expires_at <= now:
            # A scope-matched public installer record may describe setup
            # without a current access target. It cannot qualify the target.
            if include_setup is True and (viewer_id == maker or ledger._eligible_checker(viewer_id)):
                return replace(unavailable(), source_setup=_pre_access_setup(source, connection_id, now))
            return unavailable()

        def present(posture):
            # Display-only installer readback. Confirmation/auth and writers
            # use the default False and remain independent of status.
            if include_setup is True:
                return replace(posture, source_setup=read_native_setup_status(source=source, target=target, now=now))
            return posture

        acquire_resource_admission_locks(f'combined-technical-request:{connection_id}')
        locked = ledger._latest(ledger._REQUEST_TARGET, connection_id)
        if previous is None:
            return present(_ready('ready', target, viewer_id, maker)) if locked is None else unavailable()
        if ledger._historical(locked, connection_id) != previous:
            return unavailable()
        checker = viewer_id != maker and ledger._eligible_checker(viewer_id)
        if viewer_id != maker and not checker:
            return unavailable()
        job = db.session.execute(
            select(JobExecution)
            .where(JobExecution.public_id == previous.job_public_id)
            .with_for_update(of=JobExecution)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if job is not None:
            if (
                job.integration_instance_id != connection_id
                or job.requested_by_user_id != maker
                or job.operation != ledger._OPERATION
            ):
                return unavailable()
            if job.status in _ACTIVE:
                return CombinedReviewPosture(
                    'inflight',
                    'Preflight In Progress',
                    'pending',
                    'Wait for the current result or verified cleanup. Do not start another attempt.',
                )
            if job.status != 'partially_succeeded':
                return CombinedReviewPosture(
                    'unavailable',
                    'Review Required',
                    'blocked',
                    'Review the recorded outcome and reconcile cleanup before a new attempt.',
                )
            recorded = ledger.recorded_partial_review_state(source, target, locked, job, actor_id=maker, now=now)
            if recorded == 'unqualified':
                return CombinedReviewPosture(
                    'unavailable',
                    'Review Required',
                    'blocked',
                    'The recorded result requires verification before another review.',
                )
            if recorded == 'recorded' or now < previous.expires_at:
                return present(
                    CombinedReviewPosture(
                        'recorded',
                        'Result Recorded',
                        'info',
                        'Complete remaining checks before a new review. Full Preflight is not verified.',
                    )
                )
        if now >= previous.expires_at:
            return present(_ready('expired', target, viewer_id, maker, previous.request_fingerprint))
        current = ledger._read_request(source, target, actor_id=maker, now=now)
        if current != previous or current.expires_at > target.expires_at:
            return unavailable()
        last = ledger._latest(ledger._DECISION_TARGET, connection_id)
        if _withdrawn(last, current, now):
            return present(_ready('withdrawn', target, viewer_id, maker, current.request_fingerprint))
        decision = ledger._read_decision(current, now)
        expiry = current.expires_at.isoformat()
        if decision is not None:
            may_withdraw = viewer_id in (maker, decision.checker_id)
            return present(
                CombinedReviewPosture(
                    'acknowledged',
                    'Review Acknowledged',
                    'normal',
                    'Read-only review acknowledged. Protected controller admission is still required.',
                    guard=current.request_fingerprint if may_withdraw else None,
                    expires_at=expiry,
                    may_withdraw=may_withdraw,
                    maker_id=maker,
                    request_fingerprint=current.request_fingerprint,
                )
            )
        if last is not None:
            if (
                type(last.metadata_json) is not dict
                or last.metadata_json.get('request_fingerprint') == current.request_fingerprint
            ):
                return unavailable()
        return present(
            CombinedReviewPosture(
                'pending',
                'Awaiting Review',
                'pending',
                'An independent Super Admin can acknowledge this read-only review.',
                guard=current.request_fingerprint if checker else None,
                expires_at=expiry,
                may_acknowledge=checker,
                maker_id=maker,
                request_fingerprint=current.request_fingerprint,
            )
        )
    except Exception:
        return unavailable()


def combined_review_digest(connection_id, viewer_id, source, posture):
    """Identity confirmation is bound to the exact eligible current review, not an action."""
    if (
        not ledger._actor(connection_id)
        or not ledger._actor(viewer_id)
        or not isinstance(posture, CombinedReviewPosture)
        or posture.execution_authorized is not False
        or not _digest(getattr(source, 'fingerprint', None))
        or not isinstance(getattr(source, 'revision', None), str)
        or re.fullmatch(r'[a-f0-9]{40}', source.revision) is None
        or not _digest(posture.guard)
    ):
        return None
    operations = {
        'request': posture.may_request,
        'acknowledge': posture.may_acknowledge,
        'withdraw': posture.may_withdraw,
    }
    if any(type(value) is not bool for value in operations.values()) or sum(operations.values()) != 1:
        return None
    states = {'request': {'ready', 'expired', 'withdrawn'}, 'acknowledge': {'pending'}, 'withdraw': {'acknowledged'}}
    if any(allowed and posture.state not in states[operation] for operation, allowed in operations.items()):
        return None
    return payload_fingerprint(
        {
            'schema': 'kaori.combined_technical_review_confirmation.v1',
            'connection_id': connection_id,
            'viewer_id': viewer_id,
            'source_revision': source.revision,
            'source_review_fingerprint': source.fingerprint,
            'state': posture.state,
            'guard': posture.guard,
            'operations': operations,
        }
    )


def combined_confirmation_ref(connection_id: int, actor: User) -> str | None:
    """Canonical rollback-only currentness guard for password and MFA."""
    session = db.session()
    if session.new or session.dirty or session.deleted:
        return None
    if not (
        review_enabled()
        and local_security_review_enabled()
        and actor.is_authenticated
        and actor.is_active
        and actor.auth_source == 'database'
        and all(actor.has_permission(key) for key in ledger._PERMISSIONS | {'jobs.view'})
    ):
        return None
    viewer_id = int(actor.id)
    db.session.rollback()
    try:
        begin_security_review_transaction()
        connection = get_enrollment_connection(connection_id)
        if (
            connection is None
            or connection.id != connection_id
            or connection.environment != 'development'
            or connection.lifecycle_status != 'active'
            or not is_source_only_inventory_preparation(connection)
        ):
            return None
        source = read_combined_review_source()
        if source is None:
            return None
        posture = review_combined_request(
            source=source, connection_id=connection_id, viewer_id=viewer_id, now=datetime.now(UTC)
        )
        ref = combined_review_digest(connection_id, viewer_id, source, posture)
        # Keep the canonical maker -> target/resource -> checker order; never
        # lock a checker before the maker when entering a review transaction.
        from app.access.scope_policy import lock_explicit_permissions

        if ref is None or not lock_explicit_permissions(viewer_id, ledger._PERMISSIONS | {'jobs.view'}):
            return None
        if read_combined_review_source() != source:
            return None
        return ref
    except (AutomationSecurityReviewDenied, SQLAlchemyError, ValueError, TypeError):
        return None
    finally:
        db.session.rollback()


@dataclass(frozen=True, slots=True, repr=False)
class ReviewAction:
    operation: str
    connection_id: int
    viewer_id: int
    request_fingerprint: str


def stage_review_action(*, source, connection_id, viewer_id, operation, guard, now):
    """Stage one explicit action under the caller-owned transaction."""
    if operation not in ('request', 'acknowledge', 'withdraw') or not _digest(guard):
        return None
    posture = review_combined_request(source=source, connection_id=connection_id, viewer_id=viewer_id, now=now)
    if posture.guard != guard:
        return None
    if operation == 'request' and posture.may_request and posture.maker_id == viewer_id:
        request = ledger.stage_combined_request(
            source=source,
            actor_id=viewer_id,
            connection_id=connection_id,
            now=now,
            expected_target_fingerprint=guard,
        )
        fingerprint = request.request_fingerprint if request is not None else None
    elif operation == 'acknowledge' and posture.may_acknowledge and posture.maker_id != viewer_id:
        decision = ledger.stage_combined_acknowledgement(
            source=source,
            actor_id=posture.maker_id,
            checker_id=viewer_id,
            connection_id=connection_id,
            now=now,
            expected_request_fingerprint=guard,
        )
        fingerprint = decision.request.request_fingerprint if decision is not None else None
    elif operation == 'withdraw' and posture.may_withdraw:
        fingerprint = (
            guard
            if ledger.stage_combined_withdrawal(
                source=source,
                actor_id=posture.maker_id,
                decision_actor_id=viewer_id,
                connection_id=connection_id,
                now=now,
                expected_request_fingerprint=guard,
            )
            else None
        )
    else:
        return None
    return ReviewAction(operation, connection_id, viewer_id, fingerprint) if _digest(fingerprint) else None


def verify_review_action(result, *, source, connection_id, viewer_id, now):
    # Independent current read after commit. Never infer success from a
    # failed readback or automatically reissue a changed/expired action.
    if type(result) is not ReviewAction or (connection_id, viewer_id) != (result.connection_id, result.viewer_id):
        return False
    posture = review_combined_request(source=source, connection_id=connection_id, viewer_id=viewer_id, now=now)
    expected = {'request': 'pending', 'acknowledge': 'acknowledged', 'withdraw': 'withdrawn'}.get(result.operation)
    return (
        expected is not None and posture.state == expected and posture.request_fingerprint == result.request_fingerprint
    )
