"""Locked current combined review posture for KAORI's existing preflight modal.

Only source-only request/decision records are represented. No worker dispatch,
material access, source selection, execution or automatic retry.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path

from sqlalchemy import select

from app.extensions.db import db
from app.infrastructure_automation import remote_combined_technical_request as ledger
from app.infrastructure_automation.remote_combined_technical_source import review_combined_technical_source_candidate
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.models.audit import AuditEvent
from app.models.job import JobExecution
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


def review_combined_request(*, source, connection_id, viewer_id, now):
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
        if target is None or target.context.connection_id != connection_id or target.expires_at <= now:
            return unavailable()
        acquire_resource_admission_locks(f'combined-technical-request:{connection_id}')
        locked = ledger._latest(ledger._REQUEST_TARGET, connection_id)
        if previous is None:
            return _ready('ready', target, viewer_id, maker) if locked is None else unavailable()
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
            if now < previous.expires_at:
                return CombinedReviewPosture(
                    'recorded',
                    'Result Recorded',
                    'info',
                    'Review the committed technical evidence. Full Preflight remains unverified.',
                )
        if now >= previous.expires_at:
            return _ready('expired', target, viewer_id, maker, previous.request_fingerprint)
        current = ledger._read_request(source, target, actor_id=maker, now=now)
        if current != previous or current.expires_at > target.expires_at:
            return unavailable()
        last = ledger._latest(ledger._DECISION_TARGET, connection_id)
        if _withdrawn(last, current, now):
            return _ready('withdrawn', target, viewer_id, maker, current.request_fingerprint)
        decision = ledger._read_decision(current, now)
        expiry = current.expires_at.isoformat()
        if decision is not None:
            may_withdraw = viewer_id in (maker, decision.checker_id)
            return CombinedReviewPosture(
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
        if last is not None:
            if (
                type(last.metadata_json) is not dict
                or last.metadata_json.get('request_fingerprint') == current.request_fingerprint
            ):
                return unavailable()
        return CombinedReviewPosture(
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
    except Exception:
        return unavailable()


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
