"""Authenticated Lifecycle review actions, with no cluster provisioning."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import cast

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue
from flask_login import current_user, login_fresh
from flask_wtf.csrf import validate_csrf
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import Conflict
from wtforms.validators import ValidationError

from app.access.authentication.action_proof import ActionProofDenied
from app.access.authentication.login_protection import LoginProtectionUnavailable
from app.access.authentication.mfa.policy import MfaPolicyError
from app.access.authentication.mfa.service import MfaVerificationError, has_recent_kaori_admission
from app.access.authentication.password_policy import LOCAL_PASSWORD_MAX_LENGTH
from app.access.authentication.session import AuthSessionError, parse_authenticated_user_identifier
from app.access.rbac.decorators import permission_required
from app.access.rbac.policy import is_local_break_glass
from app.access.scope_policy import lock_explicit_permissions
from app.common.http import htmx_target, is_htmx_request
from app.common.secret_provider_contracts import SecretProviderError
from app.extensions.db import db
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION
from app.infrastructure_automation.host_enrollment import get_enrollment_connection
from app.infrastructure_automation.inventory_maker_identity import (
    inventory_review_intent as _inventory_review_intent,
)
from app.infrastructure_automation.inventory_maker_identity import (
    stage_preview as stage_inventory_maker_preview,
)
from app.infrastructure_automation.issuer_setup_review import record_setup_review, setup_review_posture
from app.infrastructure_automation.kubernetes import inventory_publication_handoff
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.inventory_parser_job import (
    dispatch_inventory_parser_review,
    parser_review_enabled,
)
from app.infrastructure_automation.kubernetes.inventory_publication_audit import (
    InventorySnapshotAlreadyVerified,
    dispatch_inventory_approval,
    inventory_review_status,
    inventory_review_status_inputs,
    pending_inventory_review_inputs,
    record_inventory_review_request,
)
from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublicationReviewDenied
from app.infrastructure_automation.kubernetes.inventory_receipt import committed_inventory_receipt_review
from app.infrastructure_automation.kubernetes.inventory_review_confirmation import (
    CANONICAL_REVIEW_AUTHORITY,
    CanonicalInventoryReviewAuthority,
    CanonicalReviewIdentity,
)
from app.infrastructure_automation.kubernetes.inventory_store import (
    plan_inventory_store,
    preview_inventory_configuration,
)
from app.infrastructure_automation.kubernetes.plan_approval import (
    PlanApprovalDenied,
    PlanWindow,
    acknowledge_kubespray_plan,
    revoke_plan_acknowledgement,
)
from app.infrastructure_automation.kubernetes.plan_currentness import committed_kubespray_plan_currentness
from app.infrastructure_automation.pilot_access_progress import committed_pilot_access_progress
from app.infrastructure_automation.preflight_identity import PREFLIGHT_PERMISSIONS, read_preflight_confirmation
from app.infrastructure_automation.remote_job_review import RemoteReviewDenied, review_enabled
from app.infrastructure_automation.remote_preflight_target import diagnose_remote_preflight_target
from app.infrastructure_automation.remote_review_dispatch import dispatch_remote_preflight_review
from app.infrastructure_automation.security_review import (
    AutomationSecurityReviewDenied,
    begin_security_review_transaction,
    local_security_review_enabled,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from app.infrastructure_automation.workspace import build_automation_workspace
from app.models.integration import IntegrationInstance
from app.models.user import User
from app.platform_operations.jobs.dispatcher import JobWorkerUnavailable
from app.platform_operations.notifications.service import queue_transient_feedback
from app.secrets_pki.issuer_web import issuer_enrollment_entry_available, local_issuer_setup_review_scope
from app.security.credentials import CredentialEncryptionError

bp = Blueprint('infrastructure_automation_plan', __name__)


def _review_window_for_plan(connection_id: int, fingerprint: str, minutes: int) -> PlanWindow:
    connection = db.session.get(IntegrationInstance, connection_id)
    if (
        connection is None
        or connection.integration_type != 'configuration_automation'
        or connection.provider_key != 'ansible'
    ):
        raise PlanApprovalDenied()
    current = committed_kubespray_plan_currentness(connection)
    if (
        current.state != 'current_for_review'
        or current.plan_fingerprint != fingerprint
        or not current.job_public_id
        or not current.expires_at
    ):
        raise PlanApprovalDenied()
    try:
        expires = datetime.fromisoformat(current.expires_at)
    except ValueError:
        raise PlanApprovalDenied() from None
    now = datetime.now(UTC)
    if expires.tzinfo is None or expires <= now:
        raise PlanApprovalDenied()
    return PlanWindow(now, min(expires, now + timedelta(minutes=minutes)), f'KAORI-{current.job_public_id}')


@bp.post('/<int:connection_id>/plan-acknowledgement')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('jobs.execute')
def plan_acknowledgement(connection_id: int) -> ResponseReturnValue:
    """Record a review decision only; never dispatch or permit a cluster Run."""
    if not local_security_review_enabled():
        abort(404)
    if not login_fresh() or not has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC)):
        abort(403)
    try:
        validate_csrf(str(request.form.get('csrf_token') or ''))
    except ValidationError:
        abort(400)
    fingerprint = request.form.get('plan_fingerprint', '')
    operation = request.form.get('operation', 'acknowledge')
    minutes = request.form.get('window_minutes', '')
    if (
        re.fullmatch(r'[a-f0-9]{64}', fingerprint) is None
        or operation not in ('acknowledge', 'revoke')
        or (operation == 'acknowledge' and minutes not in ('5', '10', '15'))
    ):
        abort(400)
    if operation == 'acknowledge' and not is_local_break_glass(cast(User, current_user)):
        abort(403)
    checker_id = int(current_user.id)
    db.session.rollback()
    try:
        if operation == 'acknowledge':
            window = _review_window_for_plan(connection_id, fingerprint, int(minutes))
            db.session.rollback()
            acknowledge_kubespray_plan(
                connection_id=connection_id, plan_fingerprint=fingerprint, checker_id=checker_id, window=window
            )
        else:
            revoke_plan_acknowledgement(connection_id=connection_id, plan_fingerprint=fingerprint, actor_id=checker_id)
    except (PlanApprovalDenied, SQLAlchemyError, ValueError, RuntimeError):
        db.session.rollback()
        queue_transient_feedback(
            status='warning',
            title='Plan decision not recorded',
            message='Review the current Plan, checker permissions, and change window.',
            detail='No Run was admitted.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id
            ),
            action_label='Open Plans',
        )
    else:
        queue_transient_feedback(
            status='success',
            title='Plan acknowledged' if operation == 'acknowledge' else 'Plan acknowledgement withdrawn',
            message='The Plan review decision was recorded.',
            detail='This decision does not authorize or start cluster execution.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id
            ),
            action_label='Open Plans',
        )
    return redirect(
        url_for('platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id)
    )


def _inventory_review_connection(connection_id: int, *, require_fresh: bool = True) -> IntegrationInstance:
    if not local_security_review_enabled():
        abort(404)
    if require_fresh and not (
        login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC))
    ):
        abort(403)
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    return connection


_COMMITTED_INVENTORY_RECEIPTS = frozenset({'parser_unchecked', 'historical_aligned'})


def _current_publish_fingerprint(connection_id: int, actor_id: int, review_event: int) -> str | None:
    try:
        fingerprint, _pod, _service, _expires = dispatch_inventory_approval(
            connection_id, requester_id=actor_id, expected_review_id=review_event, now=datetime.now(UTC)
        )
    except InventoryPublicationReviewDenied:
        return None
    return fingerprint


@bp.get('/<int:connection_id>/inventory-publication-status')
@permission_required('integrations.manage')
@permission_required('inventory.view')
def inventory_publication_status(connection_id: int) -> ResponseReturnValue:
    """Show review, historical receipt, and the explicitly admitted publisher action."""
    if not local_security_review_enabled():
        abort(404)
    if not is_htmx_request() or htmx_target() != f'automation-inventory-publication-status-content-{connection_id}':
        abort(400)
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    status = None
    publish_review_id = None
    publisher_status = None
    receipt_state = 'unavailable'
    receipt_matches_review = False
    reviewed_snapshot_needs_publish = False
    parser_verified = False
    parser_fingerprint = None
    actor_id = int(current_user.id)
    try:
        snapshot = inventory_review_status_inputs(connection_id, viewer_id=actor_id)
        if snapshot is not None:
            event_id, pod_cidr, service_cidr = snapshot
            intent = _inventory_review_intent(connection, pod_cidr, service_cidr)
            status = inventory_review_status(intent, viewer_id=actor_id, expected_event_id=event_id)
        receipt = committed_inventory_receipt_review(connection)
        receipt_state, parser_verified = receipt.state, receipt.parser_verified
        if (
            parser_review_enabled()
            and receipt_state == 'parser_unchecked'
            and receipt.provider_label == 'OpenBao'
            and current_user.has_permission('jobs.execute')
        ):
            parser_fingerprint = receipt.fingerprint
        if status == 'reviewed' and snapshot is not None:
            expected = _current_publish_fingerprint(connection_id, actor_id, snapshot[0])
            receipt_matches_review = (
                expected is not None
                and receipt_state in _COMMITTED_INVENTORY_RECEIPTS
                and receipt.fingerprint == expected
            )
            reviewed_snapshot_needs_publish = expected is not None and not receipt_matches_review
            if reviewed_snapshot_needs_publish:
                dispatch = inventory_publication_handoff.for_review(
                    actor=actor_id, connection=connection_id, review_event=snapshot[0]
                )
                if dispatch is not None:
                    # Do not hold the web session transaction across writer IPC.
                    fresh = login_fresh() and has_recent_kaori_admission(
                        cast(User, current_user), now=datetime.now(UTC)
                    )
                    db.session.rollback()
                    if not inventory_publication_handoff.publication_ready(dispatch):
                        publisher_status = 'unavailable'
                    elif not fresh:
                        publisher_status = 'fresh_authentication_required'
                    else:
                        publish_review_id = snapshot[0]
    except (InventoryPublicationReviewDenied, SecretProviderError, SQLAlchemyError, ValueError):
        status = 'unavailable'
    finally:
        db.session.rollback()
    return render_template(
        'infrastructure_automation/_inventory_publication_status.html',
        review_status=status,
        receipt_state=receipt_state,
        parser_verified=parser_verified,
        reviewed_snapshot_needs_publish=reviewed_snapshot_needs_publish,
        connection_id=connection_id,
        publish_review_id=publish_review_id,
        publisher_status=publisher_status,
        parser_fingerprint=parser_fingerprint,
    )


@bp.post('/<int:connection_id>/inventory-parser-review')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('jobs.execute')
def inventory_parser_review(connection_id: int) -> ResponseReturnValue:
    """Queue offline validation of the exact committed receipt, never remote work."""
    if not local_security_review_enabled() or not parser_review_enabled():
        abort(404)
    if not login_fresh() or not has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC)):
        abort(403)
    if (
        request.mimetype != 'application/x-www-form-urlencoded'
        or not 0 < (request.content_length or 0) <= 512
        or set(request.form) != {'csrf_token', 'fingerprint'}
        or any(len(request.form.getlist(key)) != 1 for key in request.form)
        or re.fullmatch(r'[a-f0-9]{64}', request.form['fingerprint']) is None
    ):
        abort(400)
    try:
        validate_csrf(request.form['csrf_token'])
    except ValidationError:
        abort(400)
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    try:
        _, created = dispatch_inventory_parser_review(
            connection, fingerprint=request.form['fingerprint'], actor_id=int(current_user.id)
        )
        queue_transient_feedback(
            status='info',
            title='Inventory parser review queued' if created else 'Matching inventory parser review already exists',
            message='Open Publication Status to check the result.',
            detail='No hosts will be contacted.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id
            ),
            action_label='Open Inventory',
        )
    except (JobWorkerUnavailable, SQLAlchemyError, ValueError, Conflict):
        db.session.rollback()
        queue_transient_feedback(
            status='warning',
            title='Inventory parser review unavailable',
            message='Check the inventory receipt and dedicated automation worker before retrying.',
            detail='No parser review was confirmed.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id
            ),
            action_label='Open Inventory',
        )
    return redirect(
        url_for('platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id),
        code=303,
    )


@bp.post('/<int:connection_id>/inventory-publish')
@permission_required('integrations.manage')
@permission_required('inventory.view')
def publish_inventory_configuration(connection_id: int) -> ResponseReturnValue:
    """Send an exact approval ID to the separately admitted deployment publisher."""
    if not login_fresh() or not has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC)):
        abort(403)
    if (
        request.mimetype != 'application/x-www-form-urlencoded'
        or not 0 < (request.content_length or 0) <= 512
        or set(request.form) != {'csrf_token', 'review_event'}
        or any(len(request.form.getlist(key)) != 1 for key in request.form)
        or re.fullmatch(r'[1-9][0-9]{0,17}', request.form['review_event']) is None
    ):
        abort(400)
    try:
        validate_csrf(request.form['csrf_token'])
    except ValidationError:
        abort(400)
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    actor_id = int(current_user.id)
    review_event = int(request.form['review_event'])
    approved = inventory_publication_handoff.for_review(
        actor=actor_id, connection=connection_id, review_event=review_event
    )
    if approved is None:
        abort(503)
    snapshot = inventory_review_status_inputs(connection_id, viewer_id=actor_id)
    expected = _current_publish_fingerprint(connection_id, actor_id, review_event)
    if snapshot is None or snapshot[0] != review_event or expected is None:
        abort(409)
    confirmed = False
    try:
        previous = committed_inventory_receipt_review(connection)
        confirmed = previous.state in _COMMITTED_INVENTORY_RECEIPTS and previous.fingerprint == expected
        db.session.rollback()  # The publisher acquires and holds its own database locks.
        if not confirmed:
            published_fingerprint = inventory_publication_handoff.submit(approved)
            if published_fingerprint == expected:
                current = get_enrollment_connection(connection_id)
                if current is not None:
                    receipt = committed_inventory_receipt_review(current)
                    confirmed = receipt.state in _COMMITTED_INVENTORY_RECEIPTS and receipt.fingerprint == expected
    except (OSError, ValueError, SQLAlchemyError, SecretProviderError):
        confirmed = False
    finally:
        db.session.rollback()
    if confirmed:
        queue_transient_feedback(
            status='success',
            title='Inventory published',
            message='The exact OpenBao readback was recorded.',
            detail='No cluster execution was authorized.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id
            ),
            action_label='Open Inventory',
        )
    else:
        queue_transient_feedback(
            status='warning',
            title='Inventory publication not confirmed',
            message='Check Publication Status before retrying.',
            detail='No cluster execution was authorized.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id
            ),
            action_label='Open Inventory',
        )
    return redirect(
        url_for('platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id),
        code=303,
    )


@bp.post('/<int:connection_id>/inventory-publication-review')
@permission_required('integrations.manage')
@permission_required('inventory.view')
def inventory_publication_review(connection_id: int) -> ResponseReturnValue:
    """Request independent review of the exact configuration; never publish from HTTP."""
    connection = _inventory_review_connection(connection_id, require_fresh=False)
    fields = {'csrf_token', 'action', 'pod_cidr', 'service_cidr', 'snapshot'}
    if (
        request.mimetype != 'application/x-www-form-urlencoded'
        or not 0 < (request.content_length or 0) <= 1024
        or set(request.form) != fields
        or any(len(request.form.getlist(key)) != 1 for key in fields)
        or request.form['action'] != 'request'
        or re.fullmatch(r'[a-f0-9]{64}', request.form['snapshot']) is None
    ):
        abort(400)
    try:
        validate_csrf(request.form['csrf_token'])
    except ValidationError:
        abort(400)
    actor_id = int(current_user.id)
    if not (login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC))):
        ref = stage_inventory_maker_preview(
            connection_id,
            current_user,
            request.form['pod_cidr'],
            request.form['service_cidr'],
            request.form['snapshot'],
        )
        if ref is None:
            abort(409, description='Check the current inventory configuration before requesting review.')
        target = url_for(
            'platform_operations.infrastructure_automation.index',
            tab='inventory',
            connection_id=connection_id,
            inventory_confirm_ref=ref,
        )
        if is_htmx_request():
            return '', 204, {'HX-Redirect': target, 'Cache-Control': 'no-store'}
        return redirect(target, code=303)
    already_verified = False
    try:
        intent = _inventory_review_intent(connection, request.form['pod_cidr'], request.form['service_cidr'])
        db.session.rollback()
        record_inventory_review_request(intent, actor_id=actor_id, expected_snapshot=request.form['snapshot'])
    except InventorySnapshotAlreadyVerified:
        db.session.rollback()
        recorded, already_verified = False, True
        title = 'Inventory Already Verified'
        message = 'The matching inventory is recorded and validated. No new review was requested.'
    except (
        AutomationSecurityReviewDenied,
        InventoryPublicationReviewDenied,
        SecretProviderError,
        SQLAlchemyError,
        ValueError,
    ):
        db.session.rollback()
        recorded = False
        title = 'Inventory review request not recorded'
        message = 'Recheck the configuration and OpenBao scope, then retry.'
    else:
        recorded = True
        title = 'Inventory review requested'
        message = 'Waiting for a Super Admin to review this snapshot. Nothing was written to OpenBao.'
    queue_transient_feedback(
        status='success' if recorded or already_verified else 'warning',
        title=title,
        message=message,
        detail='Publication and Ansible verification remain separate.',
        action_url=url_for(
            'platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id
        ),
        action_label='Open Inventory',
    )
    if is_htmx_request() and htmx_target() == f'automation-inventory-request-{connection_id}':
        return render_template(
            'infrastructure_automation/_inventory_request_feedback.html',
            connection_id=connection_id,
            recorded=recorded,
            already_verified=already_verified,
            title=title,
            message=message,
        )
    return redirect(
        url_for('platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id),
        code=303,
    )


def _canonical_review_authority() -> CanonicalInventoryReviewAuthority | None:
    authority = current_app.extensions.get(CANONICAL_REVIEW_AUTHORITY)
    return authority if type(authority) is CanonicalInventoryReviewAuthority else None


def _canonical_review_identity(
    authority: CanonicalInventoryReviewAuthority,
    connection_id: int,
    request_event_id: int,
    expected_request: str,
) -> CanonicalReviewIdentity:
    # Application session was issued using the independent installer-bound
    # material. The Reviewer still controls the actual proof-consuming decision.
    if (
        request.host != 'localhost:5443'
        or not request.is_secure
        or any(
            name.lower() == 'forwarded' or name.lower().startswith('x-forwarded-') for name in request.headers.keys()
        )
        or not login_fresh()
        or session.get('_fresh') is not True
        or session.get('auth_source') != 'database'
        or not is_local_break_glass(cast(User, current_user))
        or connection_id != authority.intent.connection_id
        or request_event_id != authority.request_event_id
        or expected_request != authority.request_fingerprint
    ):
        abort(403)
    try:
        checker, generation = parse_authenticated_user_identifier(session.get('_user_id', ''))
    except ValueError:
        abort(403)
    if (
        checker != current_user.id
        or checker != authority.checker_id
        or generation is None
        or generation != current_user.auth_session_version
    ):
        abort(403)
    return CanonicalReviewIdentity(
        checker_id=checker,
        session_generation=generation,
        request_event_id=request_event_id,
        expected_request=expected_request,
    )


def _render_canonical_inventory_review(
    authority: CanonicalInventoryReviewAuthority,
    arguments: CanonicalReviewIdentity,
    *,
    proof: str | None = None,
    outcome: str | None = None,
    error: str | None = None,
) -> ResponseReturnValue:
    snapshot = None
    if outcome is None:
        try:
            _, expiry, observation = authority.observe(**arguments)
            snapshot = dict(
                control_planes=observation.control_planes,
                workers=observation.workers,
                inventory_fingerprint=observation.fingerprint,
                expires_at=expiry.isoformat(),
            )
        except (ActionProofDenied, InventoryPublicationReviewDenied, OSError, SQLAlchemyError):
            proof = None
            error = 'The requested snapshot is no longer current or the independent Reviewer is unavailable.'
    return render_template(
        'infrastructure_automation/_inventory_review_content.html',
        connection_id=authority.intent.connection_id,
        preview=snapshot,
        error=error,
        pod_cidr=authority.intent.pod_cidr,
        service_cidr=authority.intent.service_cidr,
        decision_request=authority.request_fingerprint if snapshot is not None else None,
        canonical_review=True,
        canonical_event=authority.request_event_id,
        canonical_proof=proof,
        canonical_outcome=outcome,
    )


def _canonical_inventory_decision(
    authority: CanonicalInventoryReviewAuthority,
    connection_id: int,
) -> ResponseReturnValue:
    data = request.form
    action = data.get('action')
    fields = {'csrf_token', 'action', 'review_request', 'request_event'}
    if action == 'confirm':
        fields |= {'password', 'totp_code'}
    elif action == 'approve':
        fields.add('proof')
    else:
        abort(400)
    if (
        request.mimetype != 'application/x-www-form-urlencoded'
        or not 0 < (request.content_length or 0) <= 4096
        or set(data) != fields
        or any(len(data.getlist(key)) != 1 for key in fields)
        or re.fullmatch(r'[1-9][0-9]{0,17}', data['request_event']) is None
        or re.fullmatch(r'[a-f0-9]{64}', data['review_request']) is None
        or (
            action == 'confirm'
            and (
                not 0 < len(data['password']) <= LOCAL_PASSWORD_MAX_LENGTH
                or re.fullmatch(r'[0-9]{6}', data['totp_code']) is None
            )
        )
        or (action == 'approve' and re.fullmatch(r'[A-Za-z0-9_-]{43}', data['proof']) is None)
    ):
        abort(400)
    if request.headers.get('Origin') != 'https://localhost:5443':
        abort(403)
    try:
        validate_csrf(data['csrf_token'])
    except ValidationError:
        abort(403)
    arguments = _canonical_review_identity(
        authority,
        connection_id,
        int(data['request_event']),
        data['review_request'],
    )
    db.session.rollback()
    if action == 'confirm':
        try:
            proof = authority.confirm(**arguments, password=data['password'], totp_code=data['totp_code'])
        except (
            MfaVerificationError,
            AuthSessionError,
            MfaPolicyError,
            ActionProofDenied,
            InventoryPublicationReviewDenied,
        ):
            return _render_canonical_inventory_review(
                authority,
                arguments,
                error='Identity or snapshot could not be confirmed. Check the current request and verification code.',
            )
        except (CredentialEncryptionError, LoginProtectionUnavailable, OSError, SQLAlchemyError):
            return _render_canonical_inventory_review(
                authority,
                arguments,
                error='Authentication is unavailable. Contact the administrator before trying again.',
            )
        return _render_canonical_inventory_review(authority, arguments, proof=proof)
    try:
        authority.approve(**arguments, proof_handle=data['proof'])
    except (ActionProofDenied, InventoryPublicationReviewDenied, OSError, SQLAlchemyError):
        return _render_canonical_inventory_review(
            authority,
            arguments,
            outcome='Review outcome not confirmed. Check Publication Status before retrying.',
        )
    return _render_canonical_inventory_review(
        authority,
        arguments,
        outcome='Review approved. Inventory has not been published.',
    )


@bp.post('/<int:connection_id>/inventory-publication-decision')
@permission_required('integrations.manage')
@permission_required('inventory.view')
def inventory_publication_decision(connection_id: int) -> ResponseReturnValue:
    """Reject legacy decision submissions; only the Protected Reviewer may commit."""
    _inventory_review_connection(connection_id)
    if not is_local_break_glass(cast(User, current_user)):
        abort(403)
    authority = _canonical_review_authority()
    if authority is not None:
        return _canonical_inventory_decision(authority, connection_id)
    fields = {'csrf_token', 'review_request'}
    if (
        request.mimetype != 'application/x-www-form-urlencoded'
        or not 0 < (request.content_length or 0) <= 1024
        or set(request.form) != fields
        or any(len(request.form.getlist(key)) != 1 for key in fields)
        or re.fullmatch(r'[a-f0-9]{64}', request.form['review_request']) is None
    ):
        abort(400)
    try:
        validate_csrf(request.form['csrf_token'])
    except ValidationError:
        abort(400)
    # This web surface is not the independently authenticated Protected Reviewer.
    # A valid editor session, CSRF token and pending fingerprint are insufficient
    # to consume a protected action proof or commit the sole reviewer decision.
    abort(409, description='Inventory approval requires the protected reviewer.')


@bp.route('/<int:connection_id>/inventory-preview', methods=['GET', 'POST'])
@permission_required('integrations.manage')
@permission_required('inventory.view')
def inventory_preview(connection_id: int) -> ResponseReturnValue:
    """Render an in-memory source-only inventory check, never a persisted receipt."""
    if not local_security_review_enabled():
        abort(404)
    canonical_authority = _canonical_review_authority()
    review_sign_in_required = (
        not login_fresh()
        if canonical_authority is not None
        else not (login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC)))
    )
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    event_arg = request.args.get('request_event') if request.method == 'GET' else None
    review_modal = False
    if event_arg is not None:
        if re.fullmatch(r'[1-9][0-9]{0,17}', event_arg) is None:
            abort(400)
        if not is_local_break_glass(cast(User, current_user)):
            abort(404)
        if is_htmx_request():
            if htmx_target() != f'automation-inventory-review-content-{connection_id}':
                abort(400)
            review_modal = True
        else:
            return redirect(
                url_for(
                    'platform_operations.infrastructure_automation.index',
                    tab='inventory',
                    connection_id=connection_id,
                    review_event=event_arg,
                )
            )
    if review_modal and canonical_authority is not None and event_arg is not None:
        arguments = _canonical_review_identity(
            canonical_authority,
            connection_id,
            int(event_arg),
            canonical_authority.request_fingerprint,
        )
        db.session.rollback()
        return _render_canonical_inventory_review(canonical_authority, arguments)
    preview = error = review_snapshot = review_status = review_confirm_ref = None
    pod_cidr = service_cidr = ''
    decision_request = None
    if request.method == 'GET' and is_local_break_glass(cast(User, current_user)) and review_sign_in_required:
        if 'request_event' in request.args:
            error = 'Sign in again to review this inventory request.'
    if request.method == 'GET' and is_local_break_glass(cast(User, current_user)) and not review_sign_in_required:
        try:
            saved = pending_inventory_review_inputs(
                connection_id,
                viewer_id=int(current_user.id),
                expected_event_id=int(event_arg) if event_arg is not None else None,
            )
            if saved is None and event_arg is not None:
                error = 'This inventory review is no longer available.'
            if saved is not None:
                pod_cidr, service_cidr, fingerprint = saved
                intent = _inventory_review_intent(connection, pod_cidr, service_cidr)
                review_status = inventory_review_status(intent, viewer_id=int(current_user.id))
                if review_status == 'pending':
                    preview = preview_inventory_configuration(
                        connection=connection, pod_cidr=pod_cidr, service_cidr=service_cidr
                    )
                    decision_request = fingerprint
                else:
                    error = 'The pending request no longer matches this inventory configuration.'
        except (SecretProviderError, SQLAlchemyError, ValueError):
            error = 'The inventory review is unavailable for the current configuration.'
        finally:
            db.session.rollback()
    if request.method == 'POST':
        fields = {'csrf_token', 'pod_cidr', 'service_cidr'}
        if (
            request.mimetype != 'application/x-www-form-urlencoded'
            or not 0 < (request.content_length or 0) <= 1024
            or set(request.form) != fields
            or any(len(request.form.getlist(key)) != 1 for key in fields)
        ):
            abort(400)
        try:
            validate_csrf(request.form['csrf_token'])
        except ValidationError:
            abort(400)
        pod_cidr, service_cidr = request.form['pod_cidr'].strip(), request.form['service_cidr'].strip()
        review_sign_in_required = not (
            login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC))
        )
        try:
            preview = preview_inventory_configuration(
                connection=connection, pod_cidr=pod_cidr, service_cidr=service_cidr
            )
            try:
                intent = _inventory_review_intent(connection, pod_cidr, service_cidr)
                review_snapshot = plan_inventory_store(intent).fingerprint
                review_status = inventory_review_status(intent, viewer_id=int(current_user.id))
            except (InventoryPublicationReviewDenied, SecretProviderError, ValueError):
                # An unconfigured provider does not invalidate the local preview.
                pass
        except (SQLAlchemyError, ValueError):
            error = 'Check the pinned source, host roles, and non-overlapping private IPv4 networks.'
        finally:
            db.session.rollback()
    if (
        request.method == 'POST'
        and preview
        and review_snapshot
        and review_sign_in_required
        and review_status not in ('pending', 'reviewed', 'changed', 'verified')
    ):
        review_confirm_ref = stage_inventory_maker_preview(
            connection_id, current_user, pod_cidr, service_cidr, review_snapshot
        )
    inventory_check_modal = (
        request.method == 'POST'
        and is_htmx_request()
        and htmx_target() == f'automation-inventory-check-content-{connection_id}'
    )
    if review_modal:
        return render_template(
            'infrastructure_automation/_inventory_review_content.html',
            connection_id=connection_id,
            pod_cidr=pod_cidr,
            service_cidr=service_cidr,
            preview=preview,
            error=error,
            decision_request=decision_request,
        )
    if request.method == 'POST' and not inventory_check_modal:
        if is_htmx_request():
            abort(400)
        # A native POST during script startup or without HTMX must show the
        # same workspace and dialog, not the legacy standalone results page.
        try:
            workspace = build_automation_workspace(
                connection_id=connection_id,
                can_inventory=True,
                can_jobs=bool(current_user.has_permission('jobs.view')),
            )
        except ValueError:
            abort(404)
        details = workspace['details']
        if (
            details is None
            or details['connection'].id != connection_id
            or not is_source_only_inventory_preparation(details['connection'])
        ):
            abort(404)
        details['inventory_preview_available'] = True
        return render_template(
            'infrastructure_automation/index.html',
            active_tab='inventory',
            selecting_scope=False,
            inventory_check_fallback={
                'pod_cidr': pod_cidr,
                'service_cidr': service_cidr,
                'preview': preview,
                'error': error,
                'review_snapshot': review_snapshot,
                'review_status': review_status,
                'review_sign_in_required': review_sign_in_required,
                'review_confirm_ref': review_confirm_ref,
            },
            **workspace,
        )
    return render_template(
        'infrastructure_automation/_inventory_check_content.html'
        if inventory_check_modal
        else 'infrastructure_automation/inventory_preview.html',
        connection_id=connection_id,
        inventory_check_modal=inventory_check_modal,
        pod_cidr=pod_cidr,
        service_cidr=service_cidr,
        preview=preview,
        error=error,
        review_snapshot=review_snapshot,
        review_status=review_status,
        decision_request=decision_request,
        review_sign_in_required=review_sign_in_required,
        review_confirm_ref=review_confirm_ref,
    )


_PREFLIGHT_VIEW_PERMISSIONS = set(PREFLIGHT_PERMISSIONS)
_PREFLIGHT_DIAGNOSIS = {
    'connection_unqualified': 'Select a current lab connection with an admitted runtime, or check its source-only setup.',
    'source_not_checked': 'Validate the pinned source on the connection first.',
    'ee_digest_unqualified': 'Record a qualified immutable execution environment in the connection.',
    'topology_unqualified': 'Verify the host inventory and its one-control-plane, two-worker topology.',
    'host_registry_unqualified': 'Review the current host references and roles.',
    'inventory_receipt_unqualified': 'Refresh the committed OpenBao inventory version and parser evidence.',
    'access_review_unqualified': 'Verify OpenBao credentials and SSH trust for the selected inventory.',
    'runtime_activation_required': 'Request independent runtime preparation. Source-only checks authorize no host access.',
}


def _require_preflight_actor(actor_id: int, connection_id: int) -> bool:
    db.session.rollback()
    try:
        begin_security_review_transaction()
        if not lock_explicit_permissions(actor_id, _PREFLIGHT_VIEW_PERMISSIONS):
            abort(403)
        connection = db.session.get(IntegrationInstance, connection_id)
        if (
            connection is None
            or connection.integration_type != 'configuration_automation'
            or connection.provider_key != 'ansible'
            or connection.lifecycle_status != 'active'
            or connection.environment not in ('development', 'testing', 'laboratory', 'sandbox')
        ):
            abort(404)
        source_only = is_source_only_inventory_preparation(connection)
        if not source_only and connection.enabled is not True:
            abort(404)
        return source_only
    finally:
        db.session.rollback()


def _check_preflight_from_ui(
    actor_id: int, connection_id: int, *, source_only: bool
) -> tuple[str, tuple[int, int, int, int] | None]:
    try:
        begin_security_review_transaction()
        if not lock_explicit_permissions(actor_id, _PREFLIGHT_VIEW_PERMISSIONS):
            abort(403)
        state, target = diagnose_remote_preflight_target(
            actor_id=actor_id,
            connection_id=connection_id,
            now=datetime.now(UTC),
            allow_source_only_diagnostics=source_only,
        )
        if target is not None and target.execution_authorized is False:
            return 'review_qualified', None
        if state == 'access_review_unqualified':
            connection = db.session.get(IntegrationInstance, connection_id)
            progress = committed_pilot_access_progress(connection, actor_id=actor_id) if connection else None
            if progress is not None:
                rows = progress['rows']
                return state, (
                    progress['reference_count'],
                    sum(row['local_grant'] == 'Active Record' for row in rows),
                    sum(row['remote_grant'] == 'Draft Recorded' for row in rows),
                    sum(row['trust'] == 'Active Record' for row in rows),
                )
        return state, None
    finally:
        db.session.rollback()


@bp.post('/<int:connection_id>/preflight-review')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('jobs.execute')
@permission_required('secrets_pki.view')
@permission_required(CREDENTIAL_USE_PERMISSION)
def preflight_review(connection_id: int) -> ResponseReturnValue:
    """Check committed prerequisites or queue evidence-only review, never host preflight."""
    if not review_enabled():
        abort(404)
    try:
        validate_csrf(str(request.form.get('csrf_token') or ''))
    except ValidationError:
        abort(400)
    action = request.form.get('action')
    if action not in ('check', 'review'):
        abort(400)
    if not login_fresh() or not has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC)):
        confirmation = read_preflight_confirmation(connection_id, cast(User, current_user))
        if confirmation is None:
            abort(403)
        if action == 'review' and not confirmation.can_review:
            abort(409)
        target = url_for(
            'platform_operations.infrastructure_automation.index',
            tab='plans',
            connection_id=connection_id,
            preflight_ref=confirmation.ref,
            _anchor='automation-preflight-prerequisites',
        )
        queue_transient_feedback(
            status='warning',
            title='Confirm Identity Required',
            message='Nothing was started. Confirm your identity, then choose the check again.',
            action_url=target,
            action_label='Open Prerequisites',
        )
        return redirect(target, code=303)
    actor_id = int(current_user.id)
    anchor = None
    try:
        source_only = _require_preflight_actor(actor_id, connection_id)
        if action == 'check':
            state, access_counts = _check_preflight_from_ui(actor_id, connection_id, source_only=source_only)
            status = 'info' if state == 'review_qualified' else 'warning'
            title = 'Preflight prerequisites checked'
            message = (
                'Committed prerequisites qualify for evidence review. No host connection was attempted.'
                if state == 'review_qualified'
                else _PREFLIGHT_DIAGNOSIS.get(state, 'Committed preflight evidence is incomplete or no longer current.')
            )
            if access_counts is not None:
                references, local, remote, trust = access_counts
                message = (
                    f'Host references: {references}/3; active local grants: {local}/3; '
                    f'remote draft records: {remote}/3; active SSH trust records: {trust}/3. '
                    'Review Host Access & Trust. No host connection was attempted.'
                )
                anchor = 'automation-host-access-heading'
        elif source_only:
            status, title = 'warning', 'Evidence review not queued'
            message = 'This is a source-only connection. Complete independent runtime preparation first.'
        else:
            _, created = dispatch_remote_preflight_review(actor_id=actor_id, connection_id=connection_id)
            status, title = 'info', 'Preflight evidence review'
            message = (
                'Evidence review queued. This job does not connect to hosts or authorize Apply.'
                if created
                else 'The matching evidence review already exists. No duplicate job was queued.'
            )
    except (AutomationPilotDenied, RemoteReviewDenied, JobWorkerUnavailable, SQLAlchemyError):
        db.session.rollback()
        status, title = 'warning', 'Preflight review unavailable'
        message = 'Review current committed evidence and the dedicated worker. This action does not open SSH.'
    queue_transient_feedback(
        status=status,
        title=title,
        message=message,
        detail='Prerequisite and evidence review do not authorize cluster execution.',
        action_url=url_for(
            'platform_operations.infrastructure_automation.index',
            tab='plans',
            connection_id=connection_id,
            _anchor=anchor,
        ),
        action_label='Open Plans',
    )
    return redirect(
        url_for(
            'platform_operations.infrastructure_automation.index',
            tab='plans',
            connection_id=connection_id,
            _anchor=anchor,
        )
    )


@bp.post('/<int:connection_id>/issuer-setup-review')
@permission_required('integrations.manage')
def issuer_setup_review(connection_id: int) -> ResponseReturnValue:
    try:
        validate_csrf(request.form.get('csrf_token'))
    except ValidationError:
        abort(400)
    scope = local_issuer_setup_review_scope()
    if scope is None:
        abort(404)
    action = request.form.get('action')
    if action not in ('request', 'approve', 'verify') or request.args:
        abort(400)
    # Filing a request records interest only. Decisions still require recent admission.
    if action != 'request' and (
        not login_fresh() or not has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC))
    ):
        if is_htmx_request():
            return '', 403, {'X-Kaori-Issuer-Review': 'recent-sign-in-required', 'Cache-Control': 'no-store'}
        abort(403, description='This setup decision requires a recent sign-in. The existing request was not changed.')
    revision = request.form.get('revision', type=int)
    if revision is None or revision < 0 or request.form.get('deployment_ref') != scope.deployment_ref:
        abort(409)
    try:
        setup = record_setup_review(
            connection_id=connection_id, scope=scope, actor_id=int(current_user.id), action=action, revision=revision
        )
    except Conflict:
        db.session.rollback()
        if not is_htmx_request():
            raise
        connection = db.session.get(IntegrationInstance, connection_id)
        setup = setup_review_posture(connection, scope, current_user)
        if setup is None:
            raise
        setup['message'] = (
            'Receipt not verified; requester not notified.'
            if action == 'verify'
            else 'This request changed; check its status before retrying.'
        )
    if is_htmx_request():
        if setup and setup['state'] == 'verified' and setup['receipt_verified']:
            setup['enrollment_entry_available'] = issuer_enrollment_entry_available(scope)
        return render_template(
            'infrastructure_automation/_issuer_setup_review.html', setup=setup, connection_id=connection_id
        )
    return redirect(
        url_for(
            'platform_operations.infrastructure_automation.index',
            tab='plans',
            connection_id=connection_id,
            _anchor='automation-issuer-setup-entry',
        ),
        code=303,
    )
