"""Governed host registration and local credential draft boundary (#5168/#6408)."""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from typing import cast

from flask import Blueprint, abort, current_app, make_response, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue
from flask_login import current_user, login_fresh
from flask_wtf.csrf import validate_csrf
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from wtforms.validators import ValidationError

from app.access.authentication.mfa.service import has_recent_kaori_admission
from app.access.rbac.decorators import any_permission_required, permission_required
from app.access.scoped_grants import (
    ScopedGrantRejected,
    ScopeGrantValidity,
    approve_kubespray_metadata_grant,
    request_kubespray_metadata_grant,
)
from app.common.http import htmx_target, is_htmx_request
from app.common.pagination import paginate_sequence
from app.extensions.db import db
from app.infrastructure_automation.access_review_inbox import (
    access_confirmation_ref,
    checker_candidates,
    expired_checker_trust_rows,
)
from app.infrastructure_automation.access_review_inbox import (
    metadata_draft_rows as _metadata_draft_rows,
)
from app.infrastructure_automation.access_review_inbox import (
    metadata_provider_id as _metadata_provider_id,
)
from app.infrastructure_automation.credential_grants import (
    CredentialGrantIntent,
    approve_source_only_credential_grant,
    request_automation_credential_grant,
    request_combined_credential_batch,
    request_remote_credential_grant_draft,
    source_only_credential_approval_ready,
)
from app.infrastructure_automation.host_access_binding import (
    HostAccessBindingDenied,
    HostAccessBindingIntent,
    available_host_access_references,
    record_host_access_reference,
    reference_confirmation_ref,
)
from app.infrastructure_automation.host_enrollment import (
    enroll_host_for_connection,
    get_enrollment_connection,
    get_scoped_host_assignment,
    host_revision,
    retire_host_for_connection,
    update_host_for_connection,
)
from app.infrastructure_automation.host_forms import (
    AutomationCombinedCredentialBatchForm,
    AutomationCredentialCheckerForm,
    AutomationCredentialDraftForm,
    AutomationExpiredConsoleRenewalForm,
    AutomationHostEditForm,
    AutomationHostEnrollmentForm,
    AutomationHostRetirementForm,
    AutomationRuntimePreparationForm,
)
from app.infrastructure_automation.host_registry import (
    AutomationHostIntent,
    AutomationInventoryDenied,
    require_ansible_connection,
)
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.managed_ssh_evidence_request import request_managed_evidence
from app.infrastructure_automation.managed_ssh_evidence_status import controller_marker
from app.infrastructure_automation.managed_ssh_evidence_view import managed_ssh_view
from app.infrastructure_automation.operator_console_review import (
    operator_console_projection,
    stage_operator_attestation,
)
from app.infrastructure_automation.pilot_access_progress import draft_selection_guard
from app.infrastructure_automation.remote_activation_request import (
    RemoteActivationRequestDenied,
    acknowledge_remote_activation_request,
    request_remote_runtime_activation,
    review_activation_handoff,
    revoke_remote_activation_acknowledgement,
    runtime_review_digest,
)
from app.infrastructure_automation.remote_job_review import review_enabled
from app.infrastructure_automation.security_review import (
    AutomationSecurityReviewDenied,
    begin_security_review_transaction,
    is_local_super_checker,
    local_security_review_enabled,
)
from app.infrastructure_automation.ssh_import_review import (
    ImportReviewDenied,
    read_import_confirmation,
    request_import_review,
    review_import,
    ssh_import_review_status,
)
from app.infrastructure_automation.ssh_trust_lifecycle import (
    SSHTrustTransitionDenied,
    expired_console_renewal_ready,
    expired_console_trust,
    latest_host_trust_revision,
    record_source_only_console_trust,
    revoke_host_trust,
    source_only_console_trust_ready,
)
from app.models.automation import (
    AutomationHostAccessBinding,
)
from app.models.secrets_pki import SecretInventoryCollectionState, SecretProviderRepresentation
from app.models.user import User
from app.platform_operations.notifications.service import queue_transient_feedback, record_operational_activity

bp = Blueprint('infrastructure_automation_hosts', __name__)


def _record_host_failure(
    connection_id: int, environment: str, operation: str, status: str, message: str, *, host_id: str | None = None
) -> None:
    """Record a scoped failure without claiming a successful inventory change."""
    metadata: dict[str, object] = {
        'connection_id': connection_id,
        'environment': environment,
        'provider': 'ansible',
        'feedback_delivery': 'toast',
    }
    if host_id is not None:
        metadata['host_id'] = host_id
    outcome = 'rejected' if status == 'warning' else 'failed'
    record_operational_activity(
        user_id=int(current_user.id),
        event_type=f'automation_host_{operation}_{outcome}',
        status=status,
        title=f'Host {operation} {outcome}',
        message=message,
        action_url=url_for(
            'platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id
        ),
        metadata=metadata,
        queue_feedback=True,
    )


@bp.route('/<int:connection_id>/new', methods=['GET', 'POST'])
@permission_required('integrations.manage')
@permission_required('inventory.view')
def new(connection_id: int) -> ResponseReturnValue:
    """Enroll a scoped non-production Linux host without admitting execution."""
    connection = get_enrollment_connection(connection_id)
    if (
        connection is None
        or connection.integration_type != 'configuration_automation'
        or connection.provider_key != 'ansible'
        or not isinstance(connection.environment, str)
    ):
        abort(404)
    environment = connection.environment
    try:
        require_ansible_connection(connection, environment=environment)
    except AutomationInventoryDenied:
        abort(404)

    form = AutomationHostEnrollmentForm()
    error = None
    if request.method == 'POST':
        if form.validate_on_submit():
            try:
                host = enroll_host_for_connection(
                    connection,
                    AutomationHostIntent(
                        name=str(form.name.data or '').strip(),
                        environment=environment,
                        address=str(form.address.data or '').strip(),
                        ssh_port=form.ssh_port.data if isinstance(form.ssh_port.data, int) else 0,
                    ),
                    role=str(form.role.data or ''),
                )
            except AutomationInventoryDenied as exc:
                db.session.rollback()
                error = str(exc)
                _record_host_failure(connection_id, environment, 'registration', 'warning', error)
            except SQLAlchemyError:
                current_app.logger.exception('Host enrollment failed for connection %s.', connection_id)
                db.session.rollback()
                error = 'Unable to save the host. Review the scoped inventory and retry.'
                _record_host_failure(connection_id, environment, 'registration', 'error', error)
            else:
                record_operational_activity(
                    user_id=int(current_user.id),
                    event_type='automation_host_registered',
                    status='success',
                    title='Host identity registered',
                    message='A Linux host and its inventory role were committed. SSH trust remains required.',
                    action_url=url_for(
                        'platform_operations.infrastructure_automation.index',
                        tab='inventory',
                        connection_id=connection.id,
                    ),
                    metadata={
                        'connection_id': connection.id,
                        'host_id': host.id,
                        'host_name': host.name,
                        'environment': environment,
                        'connection_name': connection.name,
                        'provider': 'ansible',
                        'role': str(form.role.data or ''),
                        'feedback_delivery': 'toast',
                    },
                    queue_feedback=True,
                )
                return redirect(
                    url_for(
                        'platform_operations.infrastructure_automation.index',
                        tab='inventory',
                        connection_id=connection.id,
                    )
                )
        else:
            error = 'Review the required host fields and submit the form again.'
            queue_transient_feedback(status='warning', title='Host registration rejected', message=error)

    return render_template(
        'infrastructure_automation/host_enrollment.html', connection=connection, form=form, error=error
    )


def _scoped_assignment(connection_id: int, host_id: str, *, lock: bool = False):
    """Never resolve a host except through its selected Ansible connection."""
    assignment = get_scoped_host_assignment(connection_id, host_id, lock=lock)
    if assignment is None:
        abort(404)
    return assignment


@bp.route('/<int:connection_id>/<uuid:host_id>/edit', methods=['GET', 'POST'])
@permission_required('integrations.manage')
@permission_required('inventory.view')
def edit(connection_id: int, host_id) -> ResponseReturnValue:
    """Edit exact committed identity with CSRF and a stale-form guard."""
    connection = get_enrollment_connection(connection_id)
    if connection is None or not isinstance(connection.environment, str):
        abort(404)
    environment = connection.environment
    try:
        require_ansible_connection(connection, environment=environment)
    except AutomationInventoryDenied:
        abort(404)
    assignment = _scoped_assignment(connection_id, str(host_id), lock=False)
    host = assignment.host
    revision = host_revision(assignment)
    form = (
        AutomationHostEditForm()
        if request.method == 'POST'
        else AutomationHostEditForm(
            data={
                'name': host.name,
                'address': host.address,
                'ssh_port': host.ssh_port,
                'role': assignment.role,
                'expected_revision': revision,
            }
        )
    )
    error = None
    if request.method == 'POST':
        if form.validate_on_submit():
            try:
                update_host_for_connection(
                    connection,
                    assignment,
                    AutomationHostIntent(
                        name=str(form.name.data or '').strip(),
                        environment=environment,
                        address=str(form.address.data or '').strip(),
                        ssh_port=form.ssh_port.data if isinstance(form.ssh_port.data, int) else 0,
                    ),
                    role=str(form.role.data or ''),
                    expected_revision=str(form.expected_revision.data or ''),
                )
            except AutomationInventoryDenied as exc:
                db.session.rollback()
                error = str(exc)
                _record_host_failure(connection_id, environment, 'update', 'warning', error, host_id=str(host_id))
            except SQLAlchemyError:
                current_app.logger.exception('Host edit failed for connection %s.', connection_id)
                db.session.rollback()
                error = 'Unable to update the scoped host inventory.'
                _record_host_failure(connection_id, environment, 'update', 'error', error, host_id=str(host_id))
            else:
                record_operational_activity(
                    user_id=int(current_user.id),
                    event_type='automation_host_updated',
                    status='success',
                    title='Host identity updated',
                    message='The committed host inventory changed; review any previous Plan again.',
                    action_url=url_for(
                        'platform_operations.infrastructure_automation.index',
                        tab='inventory',
                        connection_id=connection_id,
                    ),
                    metadata={
                        'connection_id': connection_id,
                        'host_id': host.id,
                        'host_name': host.name,
                        'environment': environment,
                        'connection_name': connection.name,
                        'provider': 'ansible',
                        'role': assignment.role,
                        'feedback_delivery': 'toast',
                    },
                    queue_feedback=True,
                )
                return redirect(
                    url_for(
                        'platform_operations.infrastructure_automation.index',
                        tab='inventory',
                        connection_id=connection_id,
                    )
                )
        else:
            error = 'Review the required fields and submit the form again.'
            queue_transient_feedback(status='warning', title='Host update rejected', message=error)
    return render_template(
        'infrastructure_automation/host_edit.html',
        connection=connection,
        host=host,
        form=form,
        error=error,
    )


@bp.post('/<int:connection_id>/<uuid:host_id>/retire')
@permission_required('integrations.manage')
@permission_required('inventory.view')
def retire(connection_id: int, host_id) -> ResponseReturnValue:
    """Only an explicitly confirmed, CSRF-protected POST retires an exclusive asset."""
    connection = get_enrollment_connection(connection_id)
    if connection is None or not isinstance(connection.environment, str):
        abort(404)
    environment = connection.environment
    try:
        require_ansible_connection(connection, environment=environment)
    except AutomationInventoryDenied:
        abort(404)
    assignment = _scoped_assignment(connection_id, str(host_id), lock=False)
    form = AutomationHostRetirementForm()
    inventory_url = url_for(
        'platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id
    )
    if not form.validate_on_submit():
        if form.errors.get('csrf_token'):
            abort(400)
        queue_transient_feedback(
            status='warning', title='Host retirement rejected', message='Review the host and confirm its exact name.'
        )
        return redirect(inventory_url)
    try:
        host = retire_host_for_connection(
            connection,
            assignment,
            expected_revision=str(form.expected_revision.data or ''),
            confirmation=str(form.confirm_name.data or '').strip(),
        )
    except AutomationInventoryDenied as exc:
        current_app.logger.info('Host retirement denied for connection %s: %s', connection_id, type(exc).__name__)
        db.session.rollback()
        _record_host_failure(connection_id, environment, 'retirement', 'warning', str(exc), host_id=str(host_id))
        return redirect(inventory_url)
    except SQLAlchemyError:
        current_app.logger.exception('Host retirement failed for connection %s.', connection_id)
        db.session.rollback()
        _record_host_failure(
            connection_id,
            environment,
            'retirement',
            'error',
            'Unable to retire the scoped host. Review and retry.',
            host_id=str(host_id),
        )
        return redirect(inventory_url)
    record_operational_activity(
        user_id=int(current_user.id),
        event_type='automation_host_retired',
        status='success',
        title='Host inventory identity retired',
        message='The host membership is disabled. Review previous Plans; fingerprint-bound invalidation is gated under #5163.',
        action_url=url_for(
            'platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id
        ),
        metadata={
            'connection_id': connection_id,
            'host_id': host.id,
            'host_name': host.name,
            'environment': environment,
            'connection_name': connection.name,
            'provider': 'ansible',
            'role': assignment.role,
            'feedback_delivery': 'toast',
        },
        queue_feedback=True,
    )
    return redirect(
        url_for('platform_operations.infrastructure_automation.index', tab='inventory', connection_id=connection_id)
    )


def _host_reference_digest(value: str) -> str | None:
    """Normalize a public fingerprint only; this does not establish host trust."""
    if re.fullmatch(r'sha256:[0-9a-f]{64}', value):
        return value
    if re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}', value) is None:
        return None
    encoded = value.removeprefix('SHA256:')
    digest = base64.b64decode(encoded + '=', validate=True)
    if len(digest) != 32 or base64.b64encode(digest).decode('ascii').rstrip('=') != encoded:
        return None
    return 'sha256:' + digest.hex()


_HOST_REFERENCE_FIELDS = {
    'csrf_token',
    'host_revision',
    'scope_ref',
    'secret_identity_id',
    'secret_version',
    'host_key_digest',
}


def _metadata_collection_present(instance_id: int) -> bool:
    result = db.session.scalar(
        select(SecretInventoryCollectionState.id)
        .join(
            SecretProviderRepresentation,
            (
                (
                    SecretProviderRepresentation.integration_instance_id
                    == SecretInventoryCollectionState.integration_instance_id
                )
                & (SecretProviderRepresentation.provider_namespace == SecretInventoryCollectionState.provider_namespace)
                & (SecretProviderRepresentation.mount == SecretInventoryCollectionState.mount)
                & (SecretProviderRepresentation.last_observed_at == SecretInventoryCollectionState.last_observed_at)
            ),
        )
        .where(
            SecretInventoryCollectionState.integration_instance_id == instance_id,
            SecretInventoryCollectionState.provider_namespace == '',
            SecretInventoryCollectionState.mount == 'kaori-automation',
            SecretInventoryCollectionState.status == 'ready',
            SecretInventoryCollectionState.last_observed_at >= datetime.now(UTC) - timedelta(hours=24),
            SecretProviderRepresentation.provider_key == 'openbao',
            SecretProviderRepresentation.representation_role == 'material_authority',
            SecretProviderRepresentation.observation_status == 'observed',
            SecretProviderRepresentation.current_version == 1,
            SecretProviderRepresentation.path.like('ssh-enrollment/%'),
        )
        .limit(1)
    )
    return result is not None


def _metadata_post(fields: set[str]) -> None:
    if (
        request.mimetype != 'application/x-www-form-urlencoded'
        or not 0 < (request.content_length or 0) <= 4096
        or set(request.form) != fields | {'csrf_token'}
        or any(len(request.form.getlist(name)) != 1 for name in request.form)
    ):
        abort(400)
    try:
        validate_csrf(request.form['csrf_token'])
    except ValidationError:
        abort(400)


def _access_checker_confirmation_required(connection_id: int) -> ResponseReturnValue:
    if current_user.auth_source != 'database' or not current_user.is_active:
        abort(403)
    action_url = url_for(
        'platform_operations.infrastructure_automation_hosts.access_checker', connection_id=connection_id
    )
    db.session.rollback()
    queue_transient_feedback(
        status='warning',
        title='Confirm Identity Required',
        message='Nothing was changed. Confirm your identity, then choose the review action again.',
        action_url=action_url,
        action_label='Open Access Checker',
    )
    return redirect(action_url, code=303)


def _reference_identity_required(connection_id: int, host_id, *, expected_revision: str | None = None):
    """A stale maker action returns to the exact host without replaying input."""
    _metadata_review_connection(connection_id, require_fresh=False)
    assignment = _scoped_assignment(connection_id, str(host_id))
    if expected_revision is not None and host_revision(assignment) != expected_revision:
        abort(409)
    if not reference_confirmation_ref(connection_id, str(host_id), current_user):
        abort(403)
    plans = url_for(
        'platform_operations.infrastructure_automation.index',
        tab='plans',
        connection_id=connection_id,
        access_reference_host=str(host_id),
    )
    queue_transient_feedback(
        status='warning',
        title='Confirm Identity Required',
        message='Nothing was changed. Confirm your identity, then choose the action again.',
    )
    if _is_ssh_reference_fragment():
        return '', 204, {'HX-Redirect': plans}
    return redirect(plans, code=303)


def _reference_fresh() -> bool:
    return login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC))


def _metadata_review_connection(connection_id: int, *, require_fresh: bool = True):
    if not local_security_review_enabled():
        abort(404)
    if require_fresh and (
        not login_fresh() or not has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC))
    ):
        abort(403)
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    return connection


@bp.post('/<int:connection_id>/<uuid:host_id>/metadata-review')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
def request_metadata_review(connection_id: int, host_id) -> ResponseReturnValue:
    _metadata_review_connection(connection_id, require_fresh=False)
    _metadata_post(set())
    _scoped_assignment(connection_id, str(host_id))
    if not _reference_fresh():
        return _reference_identity_required(connection_id, host_id)
    instance_id = _metadata_provider_id()
    if instance_id is None:
        abort(409)
    actor_id = int(current_user.id)
    db.session.rollback()
    try:
        request_kubespray_metadata_grant(actor_user_id=actor_id, instance_id=instance_id)
    except (ScopedGrantRejected, AutomationSecurityReviewDenied, SQLAlchemyError):
        db.session.rollback()
        queue_transient_feedback(
            status='warning',
            title='Metadata review not submitted',
            message='Check the current OpenBao collection or an existing request.',
            detail='The visibility request was not recorded.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id
            ),
            action_label='Open Plans',
        )
    else:
        queue_transient_feedback(
            status='success',
            title='Metadata review requested',
            message='An independent Super Admin can review it.',
            detail='Metadata visibility only; credential use and SSH trust remain unchanged.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id
            ),
            action_label='Open Plans',
            committed_audit=True,
        )
    return redirect(
        url_for(
            'platform_operations.infrastructure_automation_hosts.access_reference_picker',
            connection_id=connection_id,
            host_id=host_id,
        ),
        code=303,
    )


@bp.post('/<int:connection_id>/access-checker/metadata-review/<uuid:policy_id>')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('roles.manage')
@permission_required('users.manage')
def approve_metadata_review(connection_id: int, policy_id) -> ResponseReturnValue:
    _metadata_review_connection(connection_id, require_fresh=False)
    _metadata_post({'revision'})
    if not current_user.is_super_admin or current_user.auth_source != 'database':
        abort(403)
    reviewer_id = int(current_user.id)
    raw = request.form['revision']
    if re.fullmatch(r'[1-9][0-9]{0,8}', raw) is None:
        abort(400)
    instance_id = _metadata_provider_id()
    if instance_id is None or not any(
        row['id'] == str(policy_id) and row['revision_number'] == int(raw)
        for row in _metadata_draft_rows(instance_id, checker_id=reviewer_id)
    ):
        abort(409)
    if not login_fresh() or not has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC)):
        return _access_checker_confirmation_required(connection_id)
    db.session.rollback()
    try:
        approve_kubespray_metadata_grant(
            policy_id=str(policy_id), approver_user_id=reviewer_id, expected_revision=int(raw)
        )
    except (ScopedGrantRejected, AutomationSecurityReviewDenied, SQLAlchemyError):
        db.session.rollback()
        abort(409)
    queue_transient_feedback(
        status='success',
        title='Metadata visibility approved',
        message='The metadata visibility review was approved.',
        detail='Credential use and SSH trust are unchanged.',
        action_url=url_for(
            'platform_operations.infrastructure_automation_hosts.access_checker', connection_id=connection_id
        ),
        action_label='Open Access Checker',
        committed_audit=True,
    )
    return redirect(
        url_for('platform_operations.infrastructure_automation_hosts.access_checker', connection_id=connection_id),
        code=303,
    )


def _is_ssh_reference_fragment() -> bool:
    return request.headers.get('HX-Request') == 'true'


def _render_ssh_reference_picker(*, reauth_required: bool = False, **context) -> ResponseReturnValue:
    fragment = _is_ssh_reference_fragment()
    template = '_access_reference_content.html' if fragment else '_access_reference_picker.html'
    response = make_response(
        render_template(
            f'infrastructure_automation/{template}',
            reauth_required=reauth_required,
            ssh_reference_modal=fragment,
            **context,
        ),
        200,
    )
    response.vary.add('HX-Request')
    response.cache_control.no_store = True
    return response


@bp.post('/<int:connection_id>/<uuid:host_id>/ssh-import-request')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
def ssh_import_request(connection_id: int, host_id) -> ResponseReturnValue:
    _metadata_review_connection(connection_id, require_fresh=False)
    _metadata_post({'public_key'})
    _scoped_assignment(connection_id, str(host_id))
    if not _reference_fresh():
        from app.infrastructure_automation.ssh_import_review import public_fingerprint

        try:
            public_fingerprint(request.form['public_key'])
        except ImportReviewDenied:
            abort(400)
        return _reference_identity_required(connection_id, host_id)
    actor_id = int(current_user.id)
    key = request.form['public_key']
    db.session.rollback()
    try:
        request_import_review(connection_id, actor_id=actor_id, public_key=key)
    except (ImportReviewDenied, AutomationSecurityReviewDenied, SQLAlchemyError):
        db.session.rollback()
        title = 'SSH import request not recorded'
        status = 'warning'
        message = 'Check that the key is public, the connection is current and no request is already pending.'
    else:
        title = 'SSH import review requested'
        status = 'success'
        message = 'The request is in Super Admin Work Inbox. No key was imported.'
    plans = url_for('platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id)
    queue_transient_feedback(
        status=status,
        title=title,
        message=message,
        detail='SSH import, trust and execution remain separate.',
        action_url=plans,
        action_label='Open Plans',
        committed_audit=status == 'success',
    )
    if _is_ssh_reference_fragment():
        return '', 204, {'HX-Redirect': plans}
    return redirect(plans, code=303)


@bp.route('/<int:connection_id>/ssh-import-review/<int:review_id>', methods=['GET', 'POST'])
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
def ssh_import_review(connection_id: int, review_id: int) -> ResponseReturnValue:
    from app.access.rbac.policy import is_local_break_glass

    if not is_local_break_glass(cast(User, current_user)) or current_user.username != 'super':
        abort(403)
    if not local_security_review_enabled() or not 0 < review_id < 10**18:
        abort(404)
    approve = request.method == 'POST'
    fragment = is_htmx_request() and htmx_target() == f'automation-ssh-import-review-content-{connection_id}'
    refs = request.args.getlist('review_ref')
    if len(refs) > 1 or (refs and re.fullmatch(r'[a-f0-9]{64}', refs[0]) is None):
        abort(400)
    plans = url_for('platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id)
    modal_url = url_for(
        'platform_operations.infrastructure_automation.index',
        tab='plans',
        connection_id=connection_id,
        ssh_import_event=review_id,
    )
    if not approve and not fragment:
        response = redirect(
            url_for(
                'platform_operations.infrastructure_automation.index',
                tab='plans',
                connection_id=connection_id,
                ssh_import_event=review_id,
                ssh_import_ref=refs[0] if refs else None,
            ),
            code=303,
        )
    else:
        response = _ssh_import_review_response(
            connection_id,
            review_id,
            approve=approve,
            fragment=fragment,
            plans=plans,
            modal_url=modal_url,
            review_ref=refs[0] if refs else None,
        )
    response.cache_control.no_store = True
    response.vary.update(('HX-Request', 'HX-Target'))
    return response


def _ssh_import_review_response(
    connection_id: int,
    review_id: int,
    *,
    approve: bool,
    fragment: bool,
    plans: str,
    modal_url: str,
    review_ref: str | None,
):
    template = 'infrastructure_automation/_ssh_import_review.html'
    context = {'connection_id': connection_id, 'review_id': review_id}
    _metadata_review_connection(connection_id, require_fresh=False)
    fresh = _reference_fresh()
    actor_id = int(current_user.id)
    if approve:
        _metadata_post({'guard'})
        guard = request.form['guard']
        if review_ref is not None:
            abort(400)
        if re.fullmatch(r'[a-f0-9]{64}', guard) is None:
            abort(400)
    if not approve or not fresh:
        review = read_import_confirmation(connection_id, review_id, cast(User, current_user))
        if approve:
            if review is None or not compare_digest(review['guard'], guard):
                abort(409)
            queue_transient_feedback(
                status='warning',
                title='Confirm Identity Required',
                message='Nothing was changed. Confirm your identity, then review the fingerprint again.',
                action_url=modal_url,
                action_label='Open SSH Import Review',
            )
            return make_response('', 204, {'HX-Redirect': modal_url}) if fragment else redirect(modal_url, code=303)
        if review is None:
            return make_response(render_template(template, unavailable=True, **context))
        if review_ref is not None and not compare_digest(review_ref, review['guard']):
            return make_response(render_template(template, review_changed=True, **context))
        return make_response(render_template(template, review=review, reauth=not fresh, **context))
    db.session.rollback()
    try:
        review = review_import(connection_id, review_id, actor_id=actor_id, approve=True, expected_guard=guard)
    except (ImportReviewDenied, AutomationSecurityReviewDenied, SQLAlchemyError):
        db.session.rollback()
        return make_response(render_template(template, unavailable=True, **context), 200 if fragment else 409)
    queue_transient_feedback(
        status='success',
        title='SSH Import Review Approved',
        message='The public key fingerprint was reviewed.',
        detail='The credential has not been imported. SSH access remains blocked.',
        action_url=plans,
        action_label='Open Plans',
        committed_audit=True,
    )
    if not fragment:
        return redirect(plans, code=303)
    return make_response(render_template(template, review=review, approved=True, toast_fragment=True, **context))


@bp.route('/<int:connection_id>/credential-evidence', methods=['GET', 'POST'])
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('secrets_pki.use_automation_credential')
@permission_required('jobs.execute')
@permission_required('roles.manage')
@permission_required('users.manage')
def managed_ssh_evidence(connection_id: int) -> ResponseReturnValue:
    """Owner requests public evidence preparation only; no credential or Run is approved."""
    if not local_security_review_enabled():
        abort(404)
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    fragment = is_htmx_request() and htmx_target() == 'automation-managed-ssh-evidence-slot'
    modal_url = url_for(
        'platform_operations.infrastructure_automation.index',
        tab='plans',
        connection_id=connection_id,
        credential_evidence='1',
    )
    if request.method == 'GET' and not fragment:
        return redirect(modal_url, code=302)
    actor_id = int(current_user.id)
    db.session.rollback()
    now = datetime.now(UTC)
    # A missing status marker is a blocked preparation, not a missing page.
    # Keep the independently qualified marker mandatory for request creation.
    marker_present = controller_marker(connection_id) is not None
    view = (
        managed_ssh_view(connection_id=connection_id, actor_id=actor_id, now=now)
        if marker_present
        else {'state': 'unavailable'}
    )
    if request.method == 'POST':
        if (
            request.mimetype != 'application/x-www-form-urlencoded'
            or not 0 < (request.content_length or 0) <= 4096
            or set(request.form) != {'csrf_token', 'guard'}
            or any(len(request.form.getlist(k)) != 1 for k in ('csrf_token', 'guard'))
        ):
            abort(400)
        try:
            validate_csrf(request.form['csrf_token'])
        except ValidationError:
            abort(400)
        if (
            marker_present
            and view['state'] == 'requestable'
            and compare_digest(str(request.form['guard']), view['guard'])
        ):
            try:
                request_managed_evidence(
                    actor_id=actor_id,
                    connection_id=connection_id,
                    plan_ref=view['plan_ref'],
                    install_ref=view['install_ref'],
                    expected_cohort=view['cohort_ref'],
                )
            except (ValueError, SQLAlchemyError, AutomationSecurityReviewDenied):
                db.session.rollback()
        if not fragment:
            return redirect(modal_url, code=303)
        # Read the committed current state; a fragment submission must never
        # navigate or replay the POST, even when status cannot be confirmed.
        db.session.rollback()
        view = (
            managed_ssh_view(connection_id=connection_id, actor_id=actor_id, now=datetime.now(UTC))
            if controller_marker(connection_id) is not None
            else {'state': 'unavailable'}
        )
    return (
        render_template(
            'infrastructure_automation/_managed_ssh_evidence_content.html', view=view, connection_id=connection_id
        ),
        200,
        {'Cache-Control': 'no-store'},
    )


@bp.get('/<int:connection_id>/<uuid:host_id>/access-reference')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
def access_reference_picker(connection_id: int, host_id) -> ResponseReturnValue:
    if not local_security_review_enabled():
        abort(404)
    refs = request.args.getlist('review_ref')
    if len(refs) > 1 or (refs and re.fullmatch(r'[a-f0-9]{64}', refs[0]) is None):
        abort(400)
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    assignment = _scoped_assignment(connection_id, str(host_id))
    if db.session.get(AutomationHostAccessBinding, assignment.id) is not None:
        abort(409)
    fresh = _reference_fresh()
    ref = reference_confirmation_ref(connection_id, str(host_id), current_user) if not fresh or refs else None
    if not fresh:
        if ref is None:
            abort(403)
        return _render_ssh_reference_picker(
            reauth_required=True,
            choices=(),
            connection_id=connection_id,
            host_id=host_id,
            host_name=assignment.host.name,
            confirm_ref=ref,
        )
    if refs and ref != refs[0]:
        return _render_ssh_reference_picker(
            review_changed=True,
            choices=(),
            connection_id=connection_id,
            host_id=host_id,
            host_name=assignment.host.name,
        )
    try:
        choices = available_host_access_references(actor_id=int(current_user.id), connection=connection)
    except HostAccessBindingDenied:
        abort(403)
    instance_id = _metadata_provider_id() if not choices else None
    pending_metadata = bool(instance_id and _metadata_draft_rows(instance_id, principal_id=int(current_user.id)))
    metadata_ready = bool(instance_id and _metadata_collection_present(instance_id))
    return _render_ssh_reference_picker(
        metadata_ready=metadata_ready,
        metadata_pending=pending_metadata,
        ssh_import_status=(
            ssh_import_review_status(connection_id, actor_id=int(current_user.id))
            if not choices and not metadata_ready and not pending_metadata
            else None
        ),
        connection_id=connection_id,
        host_id=host_id,
        host_name=assignment.host.name,
        host_revision=host_revision(assignment),
        choices=choices,
    )


@bp.post('/<int:connection_id>/<uuid:host_id>/access-reference')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
def link_access_reference(connection_id: int, host_id) -> ResponseReturnValue:
    """Link one pre-existing scoped identity, not a key, grant, trust decision or job."""
    if not local_security_review_enabled():
        abort(404)
    if (
        request.mimetype != 'application/x-www-form-urlencoded'
        or not 0 < (request.content_length or 0) <= 4096
        or set(request.form) != _HOST_REFERENCE_FIELDS
        or any(len(request.form.getlist(name)) != 1 for name in _HOST_REFERENCE_FIELDS)
    ):
        abort(400)
    try:
        validate_csrf(request.form['csrf_token'])
    except ValidationError:
        abort(400)
    version = request.form['secret_version']
    public_fingerprint = _host_reference_digest(request.form['host_key_digest'])
    if re.fullmatch(r'[1-9][0-9]{0,8}', version) is None or public_fingerprint is None:
        abort(400)
    if not _reference_fresh():
        if re.fullmatch(r'[a-f0-9]{64}', request.form['host_revision']) is None or any(
            re.fullmatch(r'[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}', request.form[field]) is None
            for field in ('scope_ref', 'secret_identity_id')
        ):
            abort(400)
        return _reference_identity_required(connection_id, host_id, expected_revision=request.form['host_revision'])
    actor_id = int(current_user.id)
    intent = HostAccessBindingIntent(
        connection_id=connection_id,
        host_id=str(host_id),
        expected_host_revision=request.form['host_revision'],
        scope_ref=request.form['scope_ref'],
        secret_identity_id=request.form['secret_identity_id'],
        expected_secret_version=int(version),
        host_key_digest=public_fingerprint,
    )
    db.session.rollback()
    try:
        record_host_access_reference(actor_id=actor_id, intent=intent, allow_source_only_preparation=True)
    except (HostAccessBindingDenied, AutomationSecurityReviewDenied, SQLAlchemyError):
        db.session.rollback()
        queue_transient_feedback(
            status='warning',
            title='Host access reference not recorded',
            message='Review the approved provider scope and the current host and credential versions.',
            detail='No new reference was recorded.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id
            ),
            action_label='Open Plans',
        )
    else:
        queue_transient_feedback(
            status='success',
            title='Host access reference recorded',
            message='The approved SSH reference is linked to the selected host.',
            detail='Credential-use approval and independent SSH trust are still required. No Run was admitted.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id
            ),
            action_label='Open Plans',
            committed_audit=True,
        )
    plans_url = url_for('platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id)
    if _is_ssh_reference_fragment():
        return '', 204, {'HX-Redirect': plans_url}
    return redirect(plans_url, code=303)


@bp.post('/<int:connection_id>/<uuid:host_id>/credential-draft')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('secrets_pki.use_automation_credential')
@permission_required('jobs.execute')
@permission_required('roles.manage')
@permission_required('users.manage')
def credential_draft(connection_id: int, host_id) -> ResponseReturnValue:
    """Request one bounded self-scoped draft; no approval or material access."""
    if not local_security_review_enabled():
        abort(404)
    form = AutomationCredentialDraftForm()
    if not form.validate_on_submit():
        abort(400)
    actor_id = int(current_user.id)
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    assignment = _scoped_assignment(connection_id, str(host_id))
    binding = db.session.get(AutomationHostAccessBinding, assignment.id)
    if (
        binding is None
        or binding.host_revision != host_revision(assignment)
        or not compare_digest(
            str(form.guard.data or ''),
            draft_selection_guard(binding, actor_id=actor_id, connection_id=connection_id, host_id=str(host_id)),
        )
    ):
        abort(409)
    intent = CredentialGrantIntent(
        connection_id=connection_id,
        host_id=str(host_id),
        expected_host_revision=binding.host_revision,
        expected_reference_fingerprint=binding.reference_fingerprint,
    )
    writer = (
        request_remote_credential_grant_draft
        if form.operation.data == 'remote'
        else request_automation_credential_grant
    )
    # Release only this request's read transaction. The existing writer owns
    # the fresh local PostgreSQL transaction and requalifies the exact target.
    db.session.rollback()
    now = datetime.now(UTC)
    try:
        writer(
            actor_user_id=actor_id,
            principal_user_id=actor_id,
            intent=intent,
            validity=ScopeGrantValidity(now, now + timedelta(minutes=form.validity_minutes.data)),
            reason_code='operational_access',
            allow_source_only_preparation=True,
        )
    except (ScopedGrantRejected, AutomationSecurityReviewDenied, SQLAlchemyError):
        db.session.rollback()
        queue_transient_feedback(
            status='warning',
            title='Credential draft not recorded',
            message='Review current scope, credential references and existing grant records.',
            detail='No credential draft was recorded.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id
            ),
            action_label='Open Plans',
        )
    else:
        queue_transient_feedback(
            status='success',
            title='Credential draft recorded',
            message=(
                'Local draft awaits independent Super Admin review in Work Inbox.'
                if form.operation.data == 'local'
                else 'Remote draft recorded.'
            ),
            detail='Credential proof and independent runtime admission remain required.',
            action_url=url_for(
                'platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id
            ),
            action_label='Open Plans',
            committed_audit=True,
        )
    return redirect(
        url_for('platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id)
    )


@bp.post('/<int:connection_id>/combined-credential-batch')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('secrets_pki.use_automation_credential')
@permission_required('jobs.execute')
@permission_required('roles.manage')
@permission_required('users.manage')
def combined_credential_batch(connection_id: int) -> ResponseReturnValue:
    """One exact local and technical draft per registered host; no grant activation."""
    if not local_security_review_enabled():
        abort(404)
    form = AutomationCombinedCredentialBatchForm()
    if (
        request.mimetype != 'application/x-www-form-urlencoded'
        or not 0 < (request.content_length or 0) <= 4096
        or set(request.form) - {'csrf_token', 'guard', 'validity_minutes'}
        or any(len(request.form.getlist(key)) != 1 for key in request.form)
        or not form.validate_on_submit()
    ):
        abort(400)
    actor_id = int(current_user.id)
    db.session.rollback()
    now = datetime.now(UTC)
    try:
        request_combined_credential_batch(
            actor_user_id=actor_id,
            connection_id=connection_id,
            expected_guard=form.guard.data,
            validity=ScopeGrantValidity(now, now + timedelta(minutes=form.validity_minutes.data)),
        )
    except (ScopedGrantRejected, AutomationSecurityReviewDenied, SQLAlchemyError):
        db.session.rollback()
        queue_transient_feedback(
            status='warning',
            title='Credential batch not recorded',
            message='Review current access records before requesting a new technical batch.',
            detail='No credential draft was recorded.',
        )
    else:
        queue_transient_feedback(
            status='success',
            title='Credential batch recorded',
            message='Six drafts are ready for credential evidence and independent access review.',
            detail='No SSH access or execution was authorized.',
            committed_audit=True,
        )
    return redirect(
        url_for('platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id)
    )


def _checker_registry(rows, prefix: str, fields: tuple[str, ...], *, args) -> dict:
    """Filter only already-authorized presentation rows, never checker authority."""
    query = str(args.get(prefix + '_q', '') or '').strip()[:80]
    needle = query.casefold()
    filter_name = 'expiry' if prefix == 'metadata' else 'state'
    filter_value = str(args.get(prefix + '_' + filter_name, '') or '')
    allowed = {'', 'soon', 'later'} if prefix == 'metadata' else {'', 'draft', 'active', 'trust_only'}
    if filter_value not in allowed:
        filter_value = ''
    now = datetime.now(UTC)

    def matches_filter(row):
        if not filter_value:
            return True
        if prefix == 'credential':
            return row['state'] == filter_value
        expiry = row['effective_until']
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        soon = expiry <= now + timedelta(minutes=5)
        return soon if filter_value == 'soon' else not soon

    matching = [
        row
        for row in rows
        if matches_filter(row) and (not needle or any(needle in str(row[field]).casefold() for field in fields))
    ]
    visible, pagination = paginate_sequence(
        matching, page=args.get(prefix + '_page', 1), per_page=args.get(prefix + '_per_page', 5)
    )
    return {
        'rows': visible,
        'pagination': pagination,
        'query': query,
        'filter_value': filter_value,
        'total_count': len(rows),
    }


def _expired_checker_trust_rows(connection_id: int, checker_id: int, *, now: datetime) -> list[dict]:
    try:
        return expired_checker_trust_rows(connection_id, checker_id, now=now)
    except ValueError:
        abort(409)


@bp.route('/<int:connection_id>/access-checker', methods=['GET', 'POST'])
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('roles.manage')
@permission_required('users.manage')
def access_checker(connection_id: int) -> ResponseReturnValue:
    """Local authenticated checker only; no identity, proof or authority upload."""
    if not local_security_review_enabled():
        abort(404)
    checker_id = int(current_user.id)
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    form = AutomationCredentialCheckerForm()
    candidates = checker_candidates(connection_id, checker_id)
    super_checker = is_local_super_checker(cast(User, current_user))
    if len(candidates) > 32:
        abort(409)
    rows = []
    for policy, target, revision, host_name, principal_name in candidates:
        if revision.lifecycle_status == 'draft' and not super_checker:
            continue
        latest = latest_host_trust_revision(target.assignment_id)
        rows.append(
            {
                'policy_id': policy.id,
                'assignment_id': target.assignment_id,
                'revision': revision.revision_number,
                'requester_id': revision.requested_by_user_id,
                'host': host_name,
                'principal': principal_name,
                'state': revision.lifecycle_status,
                'expires': revision.effective_until,
                'trust_revision': latest.revision_number if latest else 0,
                'trust_available': latest is None or latest.lifecycle_status == 'revoked',
                'trust_expired': expired_console_trust(latest, now=datetime.now(UTC)),
                'trust_expires': latest.effective_until if latest else None,
            }
        )
    fresh = login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC))
    if request.method == 'GET':
        # Offer a decision only when the writer's exact current proof can qualify.
        # Never perform an approval during rendering, or retain the read locks.
        if super_checker:
            active_assignments = {row['assignment_id'] for row in rows if row['state'] == 'active'}
            rows.extend(
                row
                for row in _expired_checker_trust_rows(connection_id, checker_id, now=datetime.now(UTC))
                if row['assignment_id'] not in active_assignments
            )
        if len(rows) > 32:
            abort(409)
        renewal_seen = set()
        for row in rows:
            row['approval_ready'] = False
            row['trust_ready'] = False
            row['renewal_ready'] = False
            try:
                if (
                    super_checker
                    and row['trust_expired']
                    and row['state'] != 'draft'
                    and row['assignment_id'] not in renewal_seen
                ):
                    row['renewal_ready'] = expired_console_renewal_ready(
                        actor_id=checker_id,
                        connection_id=connection_id,
                        assignment_id=row['assignment_id'],
                        expected_revision=row['trust_revision'],
                        now=datetime.now(UTC),
                    )
                    if row['renewal_ready']:
                        renewal_seen.add(row['assignment_id'])
                if row['state'] == 'draft':
                    row['approval_ready'] = source_only_credential_approval_ready(
                        policy_id=row['policy_id'],
                        approver_user_id=checker_id,
                        expected_revision=row['revision'],
                        now=datetime.now(UTC),
                    )
                elif row['state'] == 'active' and row['trust_available']:
                    row['trust_ready'] = source_only_console_trust_ready(
                        policy_id=row['policy_id'],
                        requester_id=row['requester_id'],
                        verifier_id=checker_id,
                        expected_revision=row['trust_revision'],
                        expected_policy_revision=row['revision'],
                        now=datetime.now(UTC),
                    )
            except (ScopedGrantRejected, SSHTrustTransitionDenied, AutomationSecurityReviewDenied, SQLAlchemyError):
                row['approval_ready'] = False
                row['trust_ready'] = False
                row['renewal_ready'] = False
            finally:
                db.session.rollback()
        instance_id = (
            _metadata_provider_id() if current_user.is_super_admin and current_user.auth_source == 'database' else None
        )
        metadata_rows = _metadata_draft_rows(instance_id, checker_id=checker_id) if instance_id else []
        if len(metadata_rows) > 32:
            abort(409)
        console_review = (
            operator_console_projection(connection_id, checker_id, now=datetime.now(UTC)) if super_checker else None
        )
        review_refs = request.args.getlist('review_ref')
        confirmation_needed = bool(
            metadata_rows
            or any(row['approval_ready'] or row['trust_ready'] or row['renewal_ready'] for row in rows)
            or (console_review is not None and console_review['state'] in ('ready', 'renewable'))
        )
        confirm_ref = (
            access_confirmation_ref(connection_id, cast(User, current_user))
            if ((not fresh and confirmation_needed) or review_refs)
            else None
        )
        if review_refs:
            if len(review_refs) != 1 or re.fullmatch(r'[a-f0-9]{64}', review_refs[0]) is None:
                abort(400)
            if confirm_ref != review_refs[0]:
                db.session.rollback()
                queue_transient_feedback(
                    status='warning',
                    title='Review Queue Changed',
                    message='Review the latest records. Nothing was changed automatically.',
                )
                return redirect(
                    url_for(
                        'platform_operations.infrastructure_automation_hosts.access_checker',
                        connection_id=connection_id,
                    ),
                    code=303,
                )
        return render_template(
            'infrastructure_automation/access_checker.html',
            metadata_rows=metadata_rows,
            metadata_registry=_checker_registry(metadata_rows, 'metadata', ('username',), args=request.args),
            credential_registry=_checker_registry(
                rows, 'credential', ('host', 'principal', 'state'), args=request.args
            ),
            connection=connection,
            rows=rows,
            form=form,
            fresh=fresh,
            confirm_ref=confirm_ref if not fresh else None,
            confirmation_needed=confirmation_needed,
            console_review=console_review,
        )
    if not form.validate_on_submit():
        abort(400)
    if form.operation.data == 'approve' and not super_checker:
        abort(403)
    selected = next(
        (row for row in rows if row['policy_id'] == form.policy_id.data and row['revision'] == form.revision.data),
        None,
    )
    if selected is None:
        abort(409)
    action = form.operation.data
    if action == 'approve' and selected['state'] != 'draft':
        abort(409)
    if action == 'trust' and (
        selected['state'] != 'active'
        or not selected['trust_available']
        or selected['trust_revision'] != form.trust_revision.data
    ):
        abort(409)
    if not fresh:
        return _access_checker_confirmation_required(connection_id)
    # The authenticated session owns the checker identity. Writers start a
    # fresh governed transaction and recheck scope, roles, proof and revisions.
    db.session.rollback()
    try:
        if action == 'approve':
            approve_source_only_credential_grant(
                policy_id=selected['policy_id'], approver_user_id=checker_id, expected_revision=selected['revision']
            )
        else:
            record_source_only_console_trust(
                policy_id=selected['policy_id'],
                requester_id=selected['requester_id'],
                verifier_id=checker_id,
                expected_revision=selected['trust_revision'],
                expected_policy_revision=selected['revision'],
            )
    except (ScopedGrantRejected, SSHTrustTransitionDenied, AutomationSecurityReviewDenied, SQLAlchemyError):
        db.session.rollback()
        queue_transient_feedback(
            status='warning',
            title='Access preparation not recorded',
            message='Independent evidence, current scope and checker authority must all qualify.',
            detail='No credential approval or SSH trust revision was recorded.',
            action_url=url_for(
                'platform_operations.infrastructure_automation_hosts.access_checker', connection_id=connection_id
            ),
            action_label='Open Access Checker',
        )
    else:
        queue_transient_feedback(
            status='success',
            title='Access preparation recorded',
            message='The independent access preparation review was recorded.',
            detail='The connection remains disabled. Independent runtime admission is still required.',
            action_url=url_for(
                'platform_operations.infrastructure_automation_hosts.access_checker', connection_id=connection_id
            ),
            action_label='Open Access Checker',
            committed_audit=True,
        )
    return redirect(
        url_for('platform_operations.infrastructure_automation_hosts.access_checker', connection_id=connection_id)
    )


@bp.post('/<int:connection_id>/access-checker/expired-console-renewal')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('roles.manage')
@permission_required('users.manage')
def prepare_expired_console_renewal(connection_id: int) -> ResponseReturnValue:
    """Prepare a future independent console review by revoking only expired exact trust."""
    if not local_security_review_enabled():
        abort(404)
    if not is_local_super_checker(cast(User, current_user)):
        abort(403)
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    form = AutomationExpiredConsoleRenewalForm()
    if not form.validate_on_submit():
        abort(400)
    assignment_id, expected_revision = form.assignment_id.data, form.expected_revision.data
    if assignment_id is None or expected_revision is None:
        abort(400)
    if not login_fresh() or not has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC)):
        if not any(
            row['assignment_id'] == assignment_id and row['trust_revision'] == expected_revision
            for row in _expired_checker_trust_rows(connection_id, int(current_user.id), now=datetime.now(UTC))
        ):
            abort(409)
        return _access_checker_confirmation_required(connection_id)
    actor_id = int(current_user.id)
    action_url = url_for(
        'platform_operations.infrastructure_automation_hosts.access_checker', connection_id=connection_id
    )
    db.session.rollback()
    try:
        revoke_host_trust(
            actor_id=actor_id,
            connection_id=connection_id,
            assignment_id=assignment_id,
            expected_revision=expected_revision,
            expired_console_renewal=True,
        )
    except (ScopedGrantRejected, SSHTrustTransitionDenied, AutomationSecurityReviewDenied, SQLAlchemyError):
        db.session.rollback()
        queue_transient_feedback(
            status='warning',
            title='Renewal Preparation Not Recorded',
            message='The expired trust record or independent checker scope no longer qualifies.',
            detail='No SSH trust revision was recorded.',
            action_url=action_url,
            action_label='Open Access Checker',
        )
    else:
        queue_transient_feedback(
            status='success',
            title='Expired Trust Retired',
            message='Prepare fresh independent console evidence for the next trust revision.',
            detail='Previous evidence and audit retained. SSH access and execution remain blocked.',
            action_url=action_url,
            action_label='Open Access Checker',
            committed_audit=True,
        )
    return redirect(action_url)


@bp.post('/<int:connection_id>/access-checker/operator-console-observation')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('roles.manage')
@permission_required('users.manage')
def record_operator_console_observation(connection_id: int) -> ResponseReturnValue:
    """Development attestation only. No signing, trust or execution action."""
    if not local_security_review_enabled():
        abort(404)
    if not is_local_super_checker(cast(User, current_user)):
        abort(403)
    connection = get_enrollment_connection(connection_id)
    if connection is None or not is_source_only_inventory_preparation(connection):
        abort(404)
    try:
        validate_csrf(request.form.get('csrf_token'))
    except ValidationError:
        abort(400)
    fields = list(request.form.items(multi=True))
    if len(fields) > 35 or len({k for k, _ in fields}) != len(fields):
        abort(400)
    observed = {k.removeprefix('observed_'): v for k, v in fields if re.fullmatch(r'observed_[1-9][0-9]{0,9}', k)}
    if (
        set(request.form) != {'csrf_token', 'batch_ref', 'confirm_observation'} | {'observed_' + k for k in observed}
        or request.form.get('confirm_observation') != 'yes'
        or re.fullmatch(r'[a-f0-9]{64}', request.form.get('batch_ref', '')) is None
        or not observed
    ):
        abort(400)
    if not login_fresh() or not has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC)):
        return _access_checker_confirmation_required(connection_id)
    actor_id = int(current_user.id)
    db.session.rollback()
    try:
        stage_operator_attestation(
            connection_id, actor_id, batch_ref=request.form['batch_ref'], observed=observed, now=datetime.now(UTC)
        )
        db.session.commit()
    except (ValueError, SQLAlchemyError, ScopedGrantRejected, SSHTrustTransitionDenied, AutomationSecurityReviewDenied):
        db.session.rollback()
        queue_transient_feedback(
            status='warning',
            title='Console Observation Not Recorded',
            message='The current batch or independently observed fingerprint did not qualify.',
            detail='No console evidence, SSH trust or execution was authorized.',
        )
    else:
        queue_transient_feedback(
            status='success',
            title='Console Observations Recorded',
            message='Awaiting independent custody publication. SSH trust and execution remain blocked.',
            committed_audit=True,
        )
    return redirect(
        url_for('platform_operations.infrastructure_automation_hosts.access_checker', connection_id=connection_id),
        code=303,
    )


@bp.route('/<int:connection_id>/runtime-preparation', methods=['GET', 'POST'])
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('secrets_pki.use_automation_credential')
@permission_required('jobs.execute')
def runtime_preparation(connection_id: int) -> ResponseReturnValue:
    """Authenticated source-only request/acknowledgement; no worker activation."""
    if not review_enabled():
        abort(404)
    form = AutomationRuntimePreparationForm()
    refs = request.args.getlist('runtime_review_ref')
    if refs and (request.method != 'GET' or len(refs) != 1 or re.fullmatch(r'[a-f0-9]{64}', refs[0]) is None):
        abort(400)
    if request.method == 'POST':
        if not form.validate_on_submit():
            abort(400)
    fresh = login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC))
    actor_id = int(current_user.id)
    db.session.rollback()
    try:
        begin_security_review_transaction()
        connection = get_enrollment_connection(connection_id)
        if connection is None or not is_source_only_inventory_preparation(connection):
            abort(404)
        name = connection.name
        posture = review_activation_handoff(connection_id=connection_id, actor_id=actor_id, now=datetime.now(UTC))
    except (RemoteActivationRequestDenied, AutomationSecurityReviewDenied, SQLAlchemyError):
        abort(409)
    finally:
        db.session.rollback()
    fragment = is_htmx_request() and htmx_target() == 'automation-runtime-preparation-slot'
    modal_url = url_for(
        'platform_operations.infrastructure_automation.index',
        tab='plans',
        connection_id=connection_id,
        runtime_review='1',
    )
    if request.method == 'GET':
        confirm_ref = runtime_review_digest(connection_id, actor_id, posture) if not fresh or refs else None
        if not fragment:
            return redirect(
                url_for(
                    'platform_operations.infrastructure_automation.index',
                    tab='plans',
                    connection_id=connection_id,
                    runtime_review='1',
                    runtime_review_ref=refs[0] if refs else None,
                ),
                code=302,
            )
        return (
            render_template(
                'infrastructure_automation/runtime_preparation.html',
                connection_id=connection_id,
                connection_name=name,
                posture=posture,
                form=form,
                fresh=fresh,
                confirm_ref=confirm_ref if not fresh else None,
                review_changed=bool(refs and refs[0] != confirm_ref),
            ),
            200,
            {'Cache-Control': 'no-store'},
        )
    action, guard = form.operation.data, str(form.guard.data or '')
    current = posture['request']
    if action == 'request' and guard != posture['selection']:
        abort(409)
    if action == 'acknowledge' and not is_local_super_checker(cast(User, current_user)):
        abort(403)
    if action == 'acknowledge' and (
        not posture['may_ack'] or current is None or guard != current['request_fingerprint']
    ):
        abort(409)
    if action == 'withdraw' and guard != posture['withdrawal']:
        abort(409)
    if not fresh:
        if current_user.auth_source != 'database' or not current_user.is_active:
            abort(403)
        db.session.rollback()
        if fragment:
            return '', 403, {'X-Kaori-Runtime-Review': 'recent-sign-in-required', 'Cache-Control': 'no-store'}
        queue_transient_feedback(
            status='warning',
            title='Confirm Identity Required',
            message='Nothing was changed. Confirm your identity, then choose the review action again.',
            action_url=modal_url,
            action_label='Open Runtime Preparation',
        )
        return redirect(modal_url, code=303)
    db.session.rollback()
    try:
        if action == 'request':
            record = request_remote_runtime_activation(
                connection_id=connection_id, actor_id=actor_id, expected_selector=guard
            )
        elif action == 'acknowledge' and current is not None:
            record = acknowledge_remote_activation_request(
                connection_id=connection_id,
                maker_id=current['requested_by'],
                checker_id=actor_id,
                request_fingerprint=guard,
            )
        elif action == 'withdraw':
            record = revoke_remote_activation_acknowledgement(
                connection_id=connection_id, actor_id=actor_id, acknowledgement_fingerprint=guard
            )
    except (RemoteActivationRequestDenied, AutomationSecurityReviewDenied, SQLAlchemyError):
        db.session.rollback()
        if fragment:
            return '', 409, {'X-Kaori-Runtime-Review': 'review-changed', 'Cache-Control': 'no-store'}
        queue_transient_feedback(
            status='warning',
            title='Runtime preparation not recorded',
            message='Current access evidence, actor permissions and request revision must qualify.',
            detail='No runtime preparation decision was recorded.',
            action_url=modal_url,
            action_label='Open Runtime Preparation',
        )
    else:
        if fragment:
            # A fresh authorized posture must independently verify the exact
            # committed decision before a success callout is shown in the modal.
            try:
                begin_security_review_transaction()
                observed = review_activation_handoff(
                    connection_id=connection_id, actor_id=actor_id, now=datetime.now(UTC)
                )
                observed_request = observed.get('request') or {}
                handoff = observed.get('handoff') or {}
                if action == 'request':
                    verified = (
                        record.get('request_fingerprint') is not None
                        and observed_request.get('request_fingerprint') == record['request_fingerprint']
                        and observed_request.get('requested_by') == actor_id
                    )
                elif action == 'acknowledge':
                    observed_ack = handoff.get('acknowledgement') or {}
                    verified = (
                        record.get('acknowledgement_fingerprint') is not None
                        and observed_ack.get('acknowledgement_fingerprint') == record['acknowledgement_fingerprint']
                        and observed_ack.get('request_fingerprint') == guard
                        and observed_ack.get('acknowledged_by') == actor_id
                    )
                else:
                    prior_ack = record.get('acknowledgement') or {}
                    verified = (
                        record.get('status') == 'revoked'
                        and prior_ack.get('acknowledgement_fingerprint') == guard
                        and observed.get('withdrawal') is None
                        and not handoff
                        and observed_request.get('request_fingerprint') == prior_ack.get('request_fingerprint')
                    )
                feedback = {
                    'tone': 'success' if verified else 'warning',
                    'title': 'Runtime Preparation Recorded' if verified else 'Runtime Review Not Verified',
                    'message': (
                        'The current decision is recorded. Independent runtime admission remains required.'
                        if verified
                        else 'Check the current request before choosing another action; nothing is retried automatically.'
                    ),
                }
                return (
                    render_template(
                        'infrastructure_automation/runtime_preparation.html',
                        connection_id=connection_id,
                        connection_name=name,
                        posture=observed,
                        form=form,
                        fresh=fresh,
                        confirm_ref=None,
                        review_changed=False,
                        feedback=feedback,
                    ),
                    200,
                    {'Cache-Control': 'no-store'},
                )
            except (RemoteActivationRequestDenied, AutomationSecurityReviewDenied, SQLAlchemyError, ValueError):
                return '', 409, {'X-Kaori-Runtime-Review': 'review-changed', 'Cache-Control': 'no-store'}
            finally:
                db.session.rollback()
        queue_transient_feedback(
            status='success',
            title='Runtime preparation recorded',
            message=(
                'Runtime review requested. An independent Super Admin can open the request in Work Inbox.'
                if action == 'request'
                else 'Decision recorded.'
            ),
            detail='Independent runtime admission remains required; no worker dispatch is authorized.',
            action_url=modal_url,
            action_label='Open Runtime Preparation',
        )
    return redirect(modal_url)


@bp.route('/<int:connection_id>/combined-technical-review', methods=['GET', 'POST'])
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('secrets_pki.use_automation_credential')
@permission_required('jobs.execute')
@permission_required('jobs.view')
def combined_technical_review(connection_id: int) -> ResponseReturnValue:
    """Current source-only review receipt; no host dispatch or admission."""
    from app.infrastructure_automation import remote_combined_technical_review_ui as ui

    if not review_enabled() or not local_security_review_enabled():
        abort(404)
    fresh = login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC))
    operation = guard = None
    if request.method == 'POST':
        if set(request.form) != {'csrf_token', 'operation', 'guard'} or any(
            len(request.form.getlist(key)) != 1 for key in request.form
        ):
            abort(400)
        try:
            validate_csrf(request.form['csrf_token'])
        except ValidationError:
            abort(400)
        operation, guard = request.form['operation'], request.form['guard']
        if operation not in ('request', 'acknowledge', 'withdraw') or re.fullmatch(r'[a-f0-9]{64}', guard) is None:
            abort(400)

    connection = get_enrollment_connection(connection_id)
    if (
        connection is None
        or connection.id != connection_id
        or connection.environment != 'development'
        or connection.lifecycle_status != 'active'
        or not is_source_only_inventory_preparation(connection)
    ):
        db.session.rollback()
        abort(404)
    viewer_id = int(current_user.id)
    local_actor = current_user.auth_source == 'database' and current_user.is_active
    db.session.rollback()
    modal_url = url_for(
        'platform_operations.infrastructure_automation.index',
        tab='plans',
        connection_id=connection_id,
        technical_review='1',
    )
    fragment = is_htmx_request() and htmx_target() == 'automation-combined-review-slot'
    review_ref = request.args.get('review_ref')
    if len(request.args.getlist('review_ref')) > 1 or (
        review_ref is not None and re.fullmatch(r'[a-f0-9]{64}', review_ref) is None
    ):
        abort(400)
    if request.method == 'GET' and not fragment:
        return redirect(
            url_for(
                'platform_operations.infrastructure_automation.index',
                tab='plans',
                connection_id=connection_id,
                technical_review='1',
                review_ref=review_ref,
            )
            if review_ref
            else modal_url
        )
    posture = ui.unavailable()
    confirm_ref = None
    feedback = None

    def read_posture(*, include_setup=False):
        source = ui.read_combined_review_source()
        if source is None:
            return ui.unavailable(), None
        try:
            begin_security_review_transaction()
            posture = ui.review_combined_request(
                source=source,
                connection_id=connection_id,
                viewer_id=viewer_id,
                now=datetime.now(UTC),
                include_setup=include_setup,
            )
            if ui.read_combined_review_source() != source:
                return ui.unavailable(), None
            return posture, ui.combined_review_digest(connection_id, viewer_id, source, posture)
        finally:
            db.session.rollback()

    if request.method == 'POST' and not fresh:
        if not local_actor:
            abort(403)
        try:
            current, ref = read_posture()
        except (AutomationSecurityReviewDenied, SQLAlchemyError, ValueError):
            db.session.rollback()
            abort(409)
        allowed = {
            'request': current.may_request,
            'acknowledge': current.may_acknowledge,
            'withdraw': current.may_withdraw,
        }
        if ref is None or current.guard != guard or not allowed[operation]:
            abort(409)
        if fragment:
            return '', 403, {'X-Kaori-Combined-Review': 'recent-sign-in-required', 'Cache-Control': 'no-store'}
        queue_transient_feedback(
            status='warning',
            title='Confirm Identity Required',
            message='Nothing was changed. Confirm your identity, then choose the review action again.',
            action_url=modal_url,
            action_label='Open Technical Review',
        )
        return redirect(modal_url, code=303)

    if request.method == 'POST':
        result = None
        try:
            source = ui.read_combined_review_source()
            if source is not None:
                begin_security_review_transaction()
                result = ui.stage_review_action(
                    source=source,
                    connection_id=connection_id,
                    viewer_id=viewer_id,
                    operation=operation,
                    guard=guard,
                    now=datetime.now(UTC),
                )
                if result is not None and ui.read_combined_review_source() == source:
                    db.session.commit()
                else:
                    result = None
                    db.session.rollback()
            if result is not None:
                verified_source = ui.read_combined_review_source()
                if verified_source == source:
                    begin_security_review_transaction()
                    verified = ui.verify_review_action(
                        result,
                        source=verified_source,
                        connection_id=connection_id,
                        viewer_id=viewer_id,
                        now=datetime.now(UTC),
                    )
                    if verified:
                        feedback = {
                            'tone': 'success',
                            'title': 'Review Recorded',
                            'message': 'The current read-only review was recorded; no host access was started.',
                        }
                db.session.rollback()
            if feedback is None:
                feedback = {
                    'tone': 'warning',
                    'title': 'Review Not Verified',
                    'message': 'Check the current review before taking another action; nothing is retried automatically.',
                }
        except Exception:
            db.session.rollback()
            feedback = {
                'tone': 'warning',
                'title': 'Review Not Verified',
                'message': 'Review the current record before retrying; the commit outcome could not be verified.',
            }

    try:
        posture, confirm_ref = read_posture(include_setup=fragment)
    except (AutomationSecurityReviewDenied, SQLAlchemyError, ValueError):
        db.session.rollback()
    # Existing Work Inbox links carry the exact pending request guard.
    # It selects a current eligible checker view only, never identity proof.
    review_changed = bool(
        review_ref and review_ref != confirm_ref and not (posture.may_acknowledge and review_ref == posture.guard)
    )
    if review_changed:
        feedback = {
            'tone': 'warning',
            'title': 'Review Changed',
            'message': 'Check the current review before continuing; no action has been recorded automatically.',
        }
    if not fragment:
        if feedback:
            queue_transient_feedback(
                status=feedback['tone'],
                title=feedback['title'],
                message=feedback['message'],
                action_url=modal_url,
                action_label='Open Technical Review',
            )
        return redirect(modal_url)
    # The managed setup review is independent of the expiring access target.
    # Never attach its decision to the existing Full Preflight review guard.
    from app.infrastructure_automation.managed_native_dns_policy_review import dns_policy_review_view
    from app.infrastructure_automation.managed_native_full_artifact_review import full_artifact_review_view
    from app.infrastructure_automation.managed_native_key_review import key_review_view
    from app.infrastructure_automation.managed_native_setup_review import owner_review_view
    from app.infrastructure_automation.network_readiness_ui import read_network_readiness

    owner_review = key_review = dns_review = artifact_review = network_readiness = None
    if local_actor:
        setup_source = ui.read_combined_review_source()
        if setup_source is not None:
            owner_review = owner_review_view(
                source=setup_source, connection_id=connection_id, actor_id=viewer_id, now=datetime.now(UTC)
            )
            key_review = key_review_view(
                source=setup_source, connection_id=connection_id, actor_id=viewer_id, now=datetime.now(UTC)
            )
            dns_review = dns_policy_review_view(
                source=setup_source, connection_id=connection_id, actor_id=viewer_id, now=datetime.now(UTC)
            )
            artifact_review = full_artifact_review_view(
                source=setup_source, connection_id=connection_id, actor_id=viewer_id, now=datetime.now(UTC)
            )
            network_readiness = read_network_readiness(
                source=setup_source, connection_id=connection_id, read_source=ui.read_combined_review_source
            )
    return (
        render_template(
            'infrastructure_automation/_combined_technical_review_content.html',
            connection_id=connection_id,
            posture=posture.presentation(),
            owner_review=owner_review,
            key_review=key_review,
            dns_review=dns_review,
            artifact_review=artifact_review,
            network_readiness=network_readiness,
            fresh=fresh,
            feedback=feedback,
            confirm_ref=confirm_ref if not fresh and local_actor else None,
            review_changed=review_changed,
        ),
        200,
        {'Cache-Control': 'no-store'},
    )


@bp.post('/<int:connection_id>/native-source-setup-approval')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('secrets_pki.use_automation_credential')
@permission_required('secrets_pki.request_credential_issuer')
@permission_required('jobs.execute')
@permission_required('jobs.view')
def native_source_setup_approval(connection_id: int) -> ResponseReturnValue:
    """One explicit owner approval of public setup; never dispatch a host job."""
    from app.infrastructure_automation import managed_native_setup_review as owner
    from app.infrastructure_automation import remote_combined_technical_review_ui as ui

    if not review_enabled() or not local_security_review_enabled():
        abort(404)
    if (
        set(request.form) != {'csrf_token', 'guard'}
        or any(len(request.form.getlist(key)) != 1 for key in request.form)
        or re.fullmatch(r'[a-f0-9]{64}', request.form['guard']) is None
    ):
        abort(400)
    try:
        validate_csrf(request.form['csrf_token'])
    except ValidationError:
        abort(400)
    connection = get_enrollment_connection(connection_id)
    if (
        connection is None
        or connection.id != connection_id
        or connection.environment != 'development'
        or not is_source_only_inventory_preparation(connection)
    ):
        db.session.rollback()
        abort(404)
    if not current_user.is_active or current_user.auth_source != 'database':
        db.session.rollback()
        abort(403)
    now = datetime.now(UTC)
    actor_id = int(current_user.id)
    generation = current_user.auth_session_version
    fresh = login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=now)
    db.session.rollback()
    modal_url = url_for(
        'platform_operations.infrastructure_automation.index',
        tab='plans',
        connection_id=connection_id,
        technical_review='1',
    )
    fragment = is_htmx_request() and htmx_target() == 'automation-combined-review-slot'
    if not fresh:
        if fragment:
            return '', 403, {'X-Kaori-Combined-Review': 'recent-sign-in-required', 'Cache-Control': 'no-store'}
        queue_transient_feedback(
            status='warning',
            title='Confirm Identity Required',
            message='Confirm your identity without signing out, then approve the current setup. Nothing was changed.',
            action_url=modal_url,
            action_label='Open Technical Review',
        )
        return redirect(modal_url, code=303)
    try:
        source = ui.read_combined_review_source()
        if source is None:
            raise ValueError('Current source unavailable')
        owner.approve_owner_review(
            source=source,
            connection_id=connection_id,
            actor_id=actor_id,
            guard=request.form['guard'],
            auth_generation=generation,
            now=now,
        )
    except Exception:
        db.session.rollback()
        if fragment:
            return '', 409, {'X-Kaori-Combined-Review': 'review-changed', 'Cache-Control': 'no-store'}
        queue_transient_feedback(
            status='warning',
            title='Setup Review Needs Attention',
            message='Check the current setup before choosing another action. Nothing is retried automatically.',
            action_url=modal_url,
            action_label='Open Technical Review',
        )
        return redirect(modal_url, code=303)
    if fragment:
        # The committed owner decision is independently read by this GET.
        return redirect(
            url_for(
                'platform_operations.infrastructure_automation_hosts.combined_technical_review',
                connection_id=connection_id,
            ),
            code=303,
        )
    return redirect(modal_url, code=303)


@bp.post('/<int:connection_id>/native-provider-key-approval')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('secrets_pki.use_automation_credential')
@any_permission_required('secrets_pki.request_credential_issuer', 'secrets_pki.approve_credential_issuer')
@permission_required('jobs.execute')
@permission_required('jobs.view')
def native_provider_key_approval(connection_id: int) -> ResponseReturnValue:
    """One exact Maker/Checker pre-key decision; never dispatch a host job."""
    from app.infrastructure_automation import managed_native_key_review as owner
    from app.infrastructure_automation import remote_combined_technical_review_ui as ui

    if not review_enabled() or not local_security_review_enabled():
        abort(404)
    if (
        set(request.form) != {'csrf_token', 'guard'}
        or any(len(request.form.getlist(key)) != 1 for key in request.form)
        or re.fullmatch(r'[a-f0-9]{64}', request.form['guard']) is None
    ):
        abort(400)
    try:
        validate_csrf(request.form['csrf_token'])
    except ValidationError:
        abort(400)
    connection = get_enrollment_connection(connection_id)
    if (
        connection is None
        or connection.id != connection_id
        or connection.environment != 'development'
        or not is_source_only_inventory_preparation(connection)
    ):
        db.session.rollback()
        abort(404)
    if not current_user.is_active or current_user.auth_source != 'database':
        db.session.rollback()
        abort(403)
    now = datetime.now(UTC)
    actor_id = int(current_user.id)
    generation = current_user.auth_session_version
    fresh = login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=now)
    db.session.rollback()
    modal_url = url_for(
        'platform_operations.infrastructure_automation.index',
        tab='plans',
        connection_id=connection_id,
        technical_review='1',
    )
    fragment = is_htmx_request() and htmx_target() == 'automation-combined-review-slot'
    if not fresh:
        if fragment:
            return '', 403, {'X-Kaori-Combined-Review': 'recent-sign-in-required', 'Cache-Control': 'no-store'}
        queue_transient_feedback(
            status='warning',
            title='Confirm Identity Required',
            message='Confirm your identity without signing out, then approve the current key review. Nothing was changed.',
            action_url=modal_url,
            action_label='Open Technical Review',
        )
        return redirect(modal_url, code=303)
    try:
        source = ui.read_combined_review_source()
        if source is None:
            raise ValueError('Current source unavailable')
        owner.approve_key_review(
            source=source,
            connection_id=connection_id,
            actor_id=actor_id,
            guard_value=request.form['guard'],
            auth_generation=generation,
            now=now,
        )
    except Exception:
        db.session.rollback()
        if fragment:
            return '', 409, {'X-Kaori-Combined-Review': 'review-changed', 'Cache-Control': 'no-store'}
        queue_transient_feedback(
            status='warning',
            title='Key Review Needs Attention',
            message='Check the current key review before choosing another action. Nothing is retried automatically.',
            action_url=modal_url,
            action_label='Open Technical Review',
        )
        return redirect(modal_url, code=303)
    if fragment:
        # The committed owner decision is independently read by this GET.
        return redirect(
            url_for(
                'platform_operations.infrastructure_automation_hosts.combined_technical_review',
                connection_id=connection_id,
            ),
            code=303,
        )
    return redirect(modal_url, code=303)


@bp.post('/<int:connection_id>/native-dns-policy-approval')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('secrets_pki.use_automation_credential')
@any_permission_required('secrets_pki.request_credential_issuer', 'secrets_pki.approve_credential_issuer')
@permission_required('jobs.execute')
@permission_required('jobs.view')
def native_dns_policy_approval(connection_id: int) -> ResponseReturnValue:
    """One exact Maker/Checker DNS policy decision; never dispatch a host job."""
    from app.infrastructure_automation import managed_native_dns_policy_review as owner
    from app.infrastructure_automation import remote_combined_technical_review_ui as ui

    if not review_enabled() or not local_security_review_enabled():
        abort(404)
    operation = request.form.get('operation')
    common = {'csrf_token', 'guard', 'operation'}
    row_fields = {'asset_id', 'dns_name', 'expected_ipv4'}
    expected = common | row_fields | {'provider_policy_reference'} if operation == 'declare' else common
    if (
        operation not in ('declare', 'confirm', 'refresh')
        or set(request.form) != expected
        or any(len(request.form.getlist(key)) != 1 for key in expected - row_fields)
        or operation == 'declare'
        and any(len(request.form.getlist(key)) != 3 for key in row_fields)
        or re.fullmatch(r'[a-f0-9]{64}', request.form['guard']) is None
    ):
        abort(400)
    rows = None
    reference = None
    if operation == 'declare':
        reference = request.form['provider_policy_reference']
        rows = [
            dict(asset_id=asset, name=name, expected_ipv4=ipv4 or None)
            for asset, name, ipv4 in zip(
                request.form.getlist('asset_id'),
                request.form.getlist('dns_name'),
                request.form.getlist('expected_ipv4'),
                strict=True,
            )
        ]
    try:
        validate_csrf(request.form['csrf_token'])
    except ValidationError:
        abort(400)
    connection = get_enrollment_connection(connection_id)
    if (
        connection is None
        or connection.id != connection_id
        or connection.environment != 'development'
        or not is_source_only_inventory_preparation(connection)
    ):
        db.session.rollback()
        abort(404)
    if not current_user.is_active or current_user.auth_source != 'database':
        db.session.rollback()
        abort(403)
    now = datetime.now(UTC)
    actor_id = int(current_user.id)
    generation = current_user.auth_session_version
    fresh = login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=now)
    db.session.rollback()
    modal_url = url_for(
        'platform_operations.infrastructure_automation.index',
        tab='plans',
        connection_id=connection_id,
        technical_review='1',
    )
    fragment = is_htmx_request() and htmx_target() == 'automation-combined-review-slot'
    if not fresh:
        if fragment:
            return '', 403, {'X-Kaori-Combined-Review': 'recent-sign-in-required', 'Cache-Control': 'no-store'}
        queue_transient_feedback(
            status='warning',
            title='Confirm Identity Required',
            message='Confirm your identity without signing out, then approve the current DNS policy review. Nothing was changed.',
            action_url=modal_url,
            action_label='Open Technical Review',
        )
        return redirect(modal_url, code=303)
    try:
        source = ui.read_combined_review_source()
        if source is None:
            raise ValueError('Current source unavailable')
        if operation == 'refresh':
            owner.request_dns_policy_refresh(
                source=source,
                connection_id=connection_id,
                actor_id=actor_id,
                guard_value=request.form['guard'],
                auth_generation=generation,
                now=now,
            )
        else:
            owner.approve_dns_policy_review(
                source=source,
                connection_id=connection_id,
                actor_id=actor_id,
                guard_value=request.form['guard'],
                auth_generation=generation,
                provider_policy_reference=reference,
                rows=rows,
                now=now,
            )
    except Exception:
        db.session.rollback()
        if fragment:
            return '', 409, {'X-Kaori-Combined-Review': 'review-changed', 'Cache-Control': 'no-store'}
        queue_transient_feedback(
            status='warning',
            title='DNS Policy Review Needs Attention',
            message='Check the current DNS policy review before choosing another action. Nothing is retried automatically.',
            action_url=modal_url,
            action_label='Open Technical Review',
        )
        return redirect(modal_url, code=303)
    if fragment:
        # The committed owner decision is independently read by this GET.
        return redirect(
            url_for(
                'platform_operations.infrastructure_automation_hosts.combined_technical_review',
                connection_id=connection_id,
            ),
            code=303,
        )
    return redirect(modal_url, code=303)


@bp.post('/<int:connection_id>/native-full-artifact-approval')
@permission_required('integrations.manage')
@permission_required('inventory.view')
@permission_required('secrets_pki.view')
@permission_required('secrets_pki.use_automation_credential')
@any_permission_required('secrets_pki.request_credential_issuer', 'secrets_pki.approve_credential_issuer')
@permission_required('jobs.execute')
@permission_required('jobs.view')
def native_full_artifact_approval(connection_id: int) -> ResponseReturnValue:
    """One exact current artifact preparation decision, never an operation."""
    from app.infrastructure_automation import managed_native_full_artifact_review as artifact
    from app.infrastructure_automation import remote_combined_technical_review_ui as ui

    if not review_enabled() or not local_security_review_enabled():
        abort(404)
    if (
        set(request.form) != {'csrf_token', 'guard'}
        or any(len(request.form.getlist(k)) != 1 for k in request.form)
        or re.fullmatch(r'[a-f0-9]{64}', request.form['guard']) is None
    ):
        abort(400)
    try:
        validate_csrf(request.form['csrf_token'])
    except ValidationError:
        abort(400)
    connection = get_enrollment_connection(connection_id)
    if (
        connection is None
        or connection.id != connection_id
        or connection.environment != 'development'
        or not is_source_only_inventory_preparation(connection)
    ):
        db.session.rollback()
        abort(404)
    if not current_user.is_active or current_user.auth_source != 'database':
        db.session.rollback()
        abort(403)
    now = datetime.now(UTC)
    actor_id = int(current_user.id)
    generation = current_user.auth_session_version
    fresh = login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=now)
    db.session.rollback()
    modal_url = url_for(
        'platform_operations.infrastructure_automation.index',
        tab='plans',
        connection_id=connection_id,
        technical_review='1',
    )
    fragment = is_htmx_request() and htmx_target() == 'automation-combined-review-slot'
    if not fresh:
        if fragment:
            return '', 403, {'X-Kaori-Combined-Review': 'recent-sign-in-required', 'Cache-Control': 'no-store'}
        queue_transient_feedback(
            status='warning',
            title='Confirm Identity Required',
            message='Confirm your identity before approving artifact preparation. Nothing was changed.',
            action_url=modal_url,
            action_label='Open Technical Review',
        )
        return redirect(modal_url, code=303)
    try:
        source = ui.read_combined_review_source()
        if source is None:
            raise ValueError('Current source unavailable')
        artifact.approve_full_artifact_review(
            source=source,
            connection_id=connection_id,
            actor_id=actor_id,
            guard_value=request.form['guard'],
            auth_generation=generation,
            now=now,
        )
    except Exception:
        db.session.rollback()
        if fragment:
            return '', 409, {'X-Kaori-Combined-Review': 'review-changed', 'Cache-Control': 'no-store'}
        queue_transient_feedback(
            status='warning',
            title='Artifact Review Needs Attention',
            message='Check the current artifact review before continuing; nothing is retried automatically.',
            action_url=modal_url,
            action_label='Open Technical Review',
        )
        return redirect(modal_url, code=303)
    if fragment:
        return redirect(
            url_for(
                'platform_operations.infrastructure_automation_hosts.combined_technical_review',
                connection_id=connection_id,
            ),
            code=303,
        )
    return redirect(modal_url, code=303)
