from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Any, cast

from celery.exceptions import CeleryError
from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue
from flask_login import current_user
from kombu.exceptions import OperationalError as KombuOperationalError
from sqlalchemy.exc import SQLAlchemyError

from app.access.rbac.decorators import permission_required
from app.integrations.deletion import DeletionBlocked
from app.integrations.runtime.presentation import runtime_history_view, runtime_observation_state_view
from app.integrations.runtime.repository import RuntimeHistoryFilters, paginate_runtime_history
from app.integrations.secrets_management.secrets_pki.inventory_presentation import vault_inventory_readiness
from app.integrations.secrets_management.secrets_pki.providers.vault.application.forms import VaultConnectionForm
from app.integrations.secrets_management.secrets_pki.providers.vault.application.registration import (
    issue_proof,
    verified_secret,
)
from app.integrations.secrets_management.secrets_pki.providers.vault.application.service import (
    delete_vault_connection,
    get_vault_connection_instance,
    latest_vault_runtime_observation,
    list_vault_connection_registry,
    save_connection,
    test_connection,
    vault_connection_deletion_guard,
)
from app.integrations.secrets_management.secrets_pki.providers.vault.client import VaultProviderError
from app.integrations.validation.state import build_validation_snapshot, get_active_validation_task_id
from app.integrations.validation.web import (
    enqueue_instance_validation,
    enqueue_runtime_health_refresh,
    snapshot_feedback_for_user,
    validate_snapshot_access,
    validation_poll_response,
)
from app.kubernetes.cluster.constants import ENVIRONMENTS
from app.models.vault import VaultInstance
from app.platform_operations.notifications.service import (
    get_navigation_notification_context,
    record_operational_activity,
)
from app.security.credentials import CredentialEncryptionError

logger = logging.getLogger(__name__)
vault_bp = Blueprint('vault', __name__, url_prefix='/integrations/secrets-management/secrets-pki/vault')


def _instance_or_404(instance_id: int) -> VaultInstance:
    instance = get_vault_connection_instance(instance_id)
    if instance is None:
        abort(404)
    return instance


def _notification() -> dict:
    return get_navigation_notification_context(user_id=int(current_user.id))


def _form_feedback(
    *,
    instance: VaultInstance | None,
    event_type: str,
    status: str,
    title: str,
    message: str,
) -> None:
    """Use the shared operational toast and Activity Audit for form actions.

    Test Connection never establishes Full Validation readiness. No Vault
    token, SecretID, endpoint query or raw provider exception is recorded.
    """
    action_url = (
        url_for('vault.edit_instance', instance_id=instance.id)
        if instance is not None
        else url_for('vault.new_instance')
    )
    record_operational_activity(
        user_id=int(current_user.id),
        event_type=event_type,
        status=status,
        title=title,
        message=message,
        action_url=action_url,
        action_label='Review Vault Connection',
        action_icon='key-round',
        metadata={'provider': 'vault', **({'instance_id': instance.id} if instance is not None else {})},
        queue_feedback=True,
        delivery_policy='audit_only',
    )


def _form_validation_message(form: VaultConnectionForm, *, action: str) -> str:
    """Name safe field labels, never user-supplied values or raw exceptions."""
    errors = getattr(form, 'errors', {})
    if 'csrf_token' in errors:
        return 'Form session expired. Reload the page and retry Test Connection.'

    field_labels = {
        'name': 'Connection Name',
        'environment': 'Environment',
        'description': 'Description',
        'endpoint': 'HTTPS Endpoint',
        'namespace': 'Vault Namespace',
        'timeout': 'Request Timeout',
        'auth_mount_mode': 'AppRole Mount',
        'auth_mount': 'Custom AppRole Mount',
        'role_id': 'AppRole RoleID',
        'secret_id': 'AppRole SecretID',
        'kv2_mounts': 'Approved KV v2 Mounts',
        'pki_mounts': 'Approved PKI Mounts',
        'pki_stored_certs_enabled': 'Stored PKI Certificate Collection',
    }
    invalid_labels = [label for key, label in field_labels.items() if key in errors]
    if not invalid_labels:
        return 'Review the form validation errors before continuing.'
    if invalid_labels == ['AppRole SecretID'] and action == 'test':
        return 'AppRole SecretID is required to test a new Vault connection.'
    visible = ', '.join(invalid_labels[:3])
    remainder = len(invalid_labels) - 3
    suffix = f' (+{remainder} other fields)' if remainder > 0 else ''
    return f'Correct {visible}{suffix} before continuing.'


def _evidence(instance: VaultInstance) -> dict:
    validation_id = get_active_validation_task_id(
        integration_type='secrets_pki',
        operation='full_validation',
        integration_instance_id=instance.integration_instance_id,
    )
    runtime_id = get_active_validation_task_id(
        integration_type='secrets_pki',
        operation='runtime_refresh',
        integration_instance_id=instance.integration_instance_id,
    )
    return {
        'validation_job': build_validation_snapshot(validation_id) if validation_id else None,
        'runtime_job': build_validation_snapshot(runtime_id) if runtime_id else None,
    }


def _committed_pki_readiness(instance: VaultInstance) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve app-composed Secrets & PKI readers; missing owners fail closed."""
    providers = current_app.extensions.get('kaori_vault_pki_readiness')
    if (
        not isinstance(providers, dict)
        or not callable(providers.get('public_pki_readiness'))
        or not callable(providers.get('stored_cert_readiness'))
    ):
        raise RuntimeError('Committed Vault PKI readiness providers are not registered.')
    public = cast(Callable[..., dict[str, Any]], providers['public_pki_readiness'])
    stored = cast(Callable[..., dict[str, Any]], providers['stored_cert_readiness'])
    return public(instance=instance), stored(instance=instance)


@vault_bp.get('/')
@permission_required('integrations.manage')
def index() -> ResponseReturnValue:
    search = request.args.get('q', '').strip()[:80]
    environment = request.args.get('environment', '').strip()
    readiness_filter = request.args.get('readiness', '').strip()
    valid_environments = {value for value, _label in ENVIRONMENTS}
    if environment not in valid_environments:
        environment = ''
    if readiness_filter not in {'ready', 'validation_required', 'blocked', 'degraded'}:
        readiness_filter = ''
    instances, pagination, registered, enabled, ready = list_vault_connection_registry(
        search=search,
        environment=environment,
        readiness_filter=readiness_filter,
        page=request.args.get('page', 1, type=int) or 1,
        per_page=request.args.get('per_page', 5, type=int) or 5,
    )
    tab = str(request.args.get('tab', 'coverage')).strip().lower()
    return render_template(
        'integrations/secrets_management/vault/index.html',
        instances=instances,
        pagination=pagination,
        registered=registered,
        ready=ready,
        attention=max(0, enabled - ready),
        disabled=max(0, registered - enabled),
        active_tab=tab if tab in {'coverage', 'registry'} else 'coverage',
        registry_search=search,
        registry_environment=environment,
        registry_readiness=readiness_filter,
        environment_options=ENVIRONMENTS,
        notification_context=_notification(),
    )


@vault_bp.route('/instances/new', methods=['GET', 'POST'])
@permission_required('integrations.manage')
def new_instance() -> ResponseReturnValue:
    form = VaultConnectionForm()
    proof = request.form.get('connection_test_proof', '')
    if form.validate_on_submit():
        values = form.to_input()
        action = str(request.form.get('action') or 'save').strip().lower()
        if action == 'test':
            try:
                test_connection(values)
                proof = issue_proof(values, int(current_user.id))
            except (VaultProviderError, ValueError, CredentialEncryptionError):
                proof = ''
                _form_feedback(
                    instance=None,
                    event_type='vault_connection_test_failed',
                    status='error',
                    title='Vault Connection Test Failed',
                    message='Check the approved HTTPS endpoint, TLS trust and AppRole credentials.',
                )
            else:
                _form_feedback(
                    instance=None,
                    event_type='vault_connection_test',
                    status='success',
                    title='Vault Connection Verified',
                    message='Vault identity and AppRole token lookup passed. Register, then run Full Validation.',
                )
        elif action == 'save':
            try:
                credential = verified_secret(proof, values, int(current_user.id))
            except CredentialEncryptionError:
                credential = None
            if credential is None:
                proof = ''
                _form_feedback(
                    instance=None,
                    event_type='vault_registration_proof_rejected',
                    status='warning',
                    title='Vault Registration Requires Verification',
                    message='Test the current connection settings again before registering.',
                )
            else:
                try:
                    instance = save_connection(replace(values, secret_id=credential))
                except (SQLAlchemyError, CredentialEncryptionError, ValueError):
                    proof = ''
                    logger.exception('Vault registration failed.')
                    _form_feedback(
                        instance=None,
                        event_type='vault_connection_registration_failed',
                        status='error',
                        title='Vault Registration Failed',
                        message='Check the connection name and encryption configuration before retrying.',
                    )
                else:
                    record_operational_activity(
                        user_id=int(current_user.id),
                        event_type='vault_connection_registered',
                        status='success',
                        title='Vault Connection Registered',
                        message='A Vault AppRole integration connection was registered.',
                        detail='Test Connection is not Full Validation; run provider validation next.',
                        action_url=url_for('vault.detail', instance_id=instance.id),
                        queue_feedback=True,
                    )
                    return redirect(url_for('vault.detail', instance_id=instance.id))
        else:
            proof = ''
            _form_feedback(
                instance=None,
                event_type='vault_registration_action_rejected',
                status='warning',
                title='Vault Registration Action Rejected',
                message='Use Test Connection before registering the Vault provider.',
            )
    elif request.method == 'POST':
        proof = ''
        _form_feedback(
            instance=None,
            event_type='vault_registration_input_rejected',
            status='warning',
            title='Vault Registration Needs Attention',
            message=_form_validation_message(form, action=str(request.form.get('action') or 'test').lower()),
        )
    return render_template(
        'integrations/secrets_management/vault/form.html',
        form=form,
        proof=proof,
        instance=None,
        notification_context=_notification(),
    )


@vault_bp.route('/instances/<int:instance_id>/edit', methods=['GET', 'POST'])
@permission_required('integrations.manage')
def edit_instance(instance_id: int) -> ResponseReturnValue:
    instance = _instance_or_404(instance_id)
    form = VaultConnectionForm(existing=instance, obj=instance)
    proof = request.form.get('connection_test_proof', '')
    if form.validate_on_submit():
        values = form.to_input()
        action = str(request.form.get('action') or 'save').strip().lower()
        if action == 'test':
            try:
                test_connection(values)
                proof = issue_proof(values, int(current_user.id))
            except (VaultProviderError, ValueError, CredentialEncryptionError):
                proof = ''
                _form_feedback(
                    instance=instance,
                    event_type='vault_connection_update_test_failed',
                    status='error',
                    title='Vault Configuration Test Failed',
                    message='Check the submitted HTTPS, TLS trust and AppRole settings.',
                )
            else:
                _form_feedback(
                    instance=instance,
                    event_type='vault_connection_update_test',
                    status='success',
                    title='Vault Configuration Verified',
                    message='The submitted connection is verified. Save, then run Full Validation.',
                )
        elif action == 'save':
            try:
                credential = verified_secret(proof, values, int(current_user.id))
            except CredentialEncryptionError:
                credential = None
            if credential is None:
                proof = ''
                _form_feedback(
                    instance=instance,
                    event_type='vault_connection_update_proof_rejected',
                    status='warning',
                    title='Vault Update Requires Verification',
                    message='Test the current configuration again before saving changes.',
                )
            else:
                try:
                    save_connection(replace(values, secret_id=credential), existing=instance)
                except (SQLAlchemyError, CredentialEncryptionError, ValueError):
                    proof = ''
                    logger.exception('Vault configuration update failed.')
                    _form_feedback(
                        instance=instance,
                        event_type='vault_connection_update_failed',
                        status='error',
                        title='Vault Configuration Not Saved',
                        message='Review the connection settings and encryption configuration.',
                    )
                else:
                    record_operational_activity(
                        user_id=int(current_user.id),
                        event_type='vault_connection_updated',
                        status='success',
                        title='Vault Connection Updated',
                        message='Vault connection configuration was saved.',
                        detail='Changed authentication or endpoint fields require a fresh Full Validation.',
                        action_url=url_for('vault.detail', instance_id=instance.id),
                        queue_feedback=True,
                    )
                    return redirect(url_for('vault.detail', instance_id=instance.id))
        else:
            proof = ''
            _form_feedback(
                instance=instance,
                event_type='vault_connection_update_action_rejected',
                status='warning',
                title='Vault Update Action Rejected',
                message='Use Test Connection before saving Vault configuration changes.',
            )
    elif request.method == 'POST':
        proof = ''
        _form_feedback(
            instance=instance,
            event_type='vault_connection_update_input_rejected',
            status='warning',
            title='Vault Configuration Needs Attention',
            message=_form_validation_message(form, action=str(request.form.get('action') or 'test').lower()),
        )
    return render_template(
        'integrations/secrets_management/vault/form.html',
        form=form,
        instance=instance,
        proof=proof,
        notification_context=_notification(),
    )


def _vault_runtime_history_view(instance: VaultInstance) -> dict[str, object]:
    """Compose only this Vault connection's immutable observations for the shared registry."""
    rows, pagination = paginate_runtime_history(
        'secrets_pki',
        str(instance.id),
        page=request.args.get('page', request.args.get('history_page', 1, type=int), type=int) or 1,
        per_page=request.args.get('per_page', request.args.get('history_per_page', 5, type=int), type=int) or 5,
        filters=RuntimeHistoryFilters(
            trigger_type=request.args.get('history_trigger', ''),
            health_status=request.args.get('history_health', ''),
            readiness=request.args.get('history_readiness', ''),
        ),
    )
    return runtime_history_view(rows, pagination=pagination)


@vault_bp.get('/instances/<int:instance_id>')
@permission_required('integrations.manage')
def detail(instance_id: int) -> ResponseReturnValue:
    instance = _instance_or_404(instance_id)
    latest_runtime_observation = latest_vault_runtime_observation(instance.id)
    runtime_state = runtime_observation_state_view(
        latest_runtime_observation,
        fallback_readiness=instance.readiness_status or 'validation_required',
        fallback_compatibility_profile=instance.compatibility_profile,
        fallback_capabilities=instance.capabilities,
    )
    public_pki, stored_pki = _committed_pki_readiness(instance)
    return render_template(
        'integrations/secrets_management/vault/detail.html',
        instance=instance,
        deletion_guard=vault_connection_deletion_guard(instance),
        evidence=_evidence(instance),
        latest_runtime_observation=latest_runtime_observation,
        inventory_readiness=vault_inventory_readiness(instance),
        public_pki_readiness=public_pki,
        stored_cert_readiness=stored_pki,
        runtime_history=_vault_runtime_history_view(instance),
        runtime_state=runtime_state,
        can_view_secrets_pki=current_user.has_permission('secrets_pki.view'),
        can_view_cert_analytics=(
            current_user.has_permission('secrets_pki.view') and current_user.has_permission('analytics.view')
        ),
        notification_context=_notification(),
    )


@vault_bp.post('/instances/<int:instance_id>/delete')
@permission_required('integrations.manage')
def delete_instance(instance_id: int) -> ResponseReturnValue:
    """Remove an unreferenced KAORI Vault registration; never mutate Vault."""
    instance = _instance_or_404(instance_id)
    name = instance.name
    try:
        delete_vault_connection(instance)
    except DeletionBlocked as exc:
        logger.warning('Vault deletion blocked for instance %s.', instance_id)
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='vault_connection_delete_blocked',
            status='warning',
            title='Vault Connection Deletion Blocked',
            message='Active jobs or retained Secrets & PKI evidence still reference this connection.',
            detail=exc.guard.message,
            action_url=url_for('vault.detail', instance_id=instance_id, _anchor='inventory'),
            queue_feedback=True,
        )
        return redirect(url_for('vault.detail', instance_id=instance_id, _anchor='inventory'))
    except SQLAlchemyError:
        logger.exception('Vault connection deletion failed for instance %s.', instance_id)
        record_operational_activity(
            user_id=int(current_user.id),
            event_type='vault_connection_delete_failed',
            status='error',
            title='Vault Connection Not Deleted',
            message='KAORI could not delete the Vault registration.',
            detail='Review database connectivity and dependent records before retrying.',
            action_url=url_for('vault.detail', instance_id=instance_id, _anchor='inventory'),
            queue_feedback=True,
        )
        return redirect(url_for('vault.detail', instance_id=instance_id, _anchor='inventory'))
    record_operational_activity(
        user_id=int(current_user.id),
        event_type='vault_connection_deleted',
        status='success',
        title='Vault Connection Deleted',
        message=f'{name} was removed from the KAORI Vault registry.',
        detail=(
            'Only the KAORI Vault registration and encrypted AppRole SecretID were removed. '
            'Vault Secrets, PKI, committed runtime history, JobExecution and Activity Audit were not deleted.'
        ),
        action_url=url_for('vault.index', tab='registry'),
        action_label='Open Vault Registry',
        action_icon='key-round',
        metadata={'instance_id': instance_id, 'provider': 'vault'},
        queue_feedback=True,
    )
    return redirect(url_for('vault.index', tab='registry'))


@vault_bp.get('/instances/<int:instance_id>/runtime/history')
@permission_required('integrations.manage')
def runtime_history(instance_id: int) -> ResponseReturnValue:
    """Render the canonical HTMX history surface from this connection's committed evidence."""
    instance = _instance_or_404(instance_id)
    return render_template(
        'integrations/secrets_management/vault/partials/_runtime_history.html',
        instance=instance,
        runtime_history=_vault_runtime_history_view(instance),
    )


@vault_bp.get('/instances/<int:instance_id>/capabilities')
@permission_required('integrations.manage')
def capability_registry(instance_id: int) -> ResponseReturnValue:
    """Read-only capability filters over persisted Vault Full Validation evidence."""
    instance = _instance_or_404(instance_id)
    return render_template(
        'integrations/secrets_management/vault/partials/_capability_registry.html',
        instance=instance,
    )


@vault_bp.post('/instances/<int:instance_id>/validate')
@permission_required('integrations.manage')
def validate(instance_id: int) -> ResponseReturnValue:
    instance = _instance_or_404(instance_id)
    if not instance.enabled:
        abort(409)
    is_htmx = request.headers.get('HX-Request') == 'true'
    validation_job: dict[str, Any] | None = None
    feedback: dict[str, Any] | None = None
    try:
        validation_job, _created = enqueue_instance_validation(
            integration_type='secrets_pki',
            integration_instance_id=instance.integration_instance_id,
            requested_by_user_id=int(current_user.id),
        )
    except (CeleryError, KombuOperationalError, OSError, RuntimeError, SQLAlchemyError, ValueError):
        logger.exception('Vault validation could not be queued.')
        feedback = record_operational_activity(
            user_id=int(current_user.id),
            event_type='vault_validation_queue_failed',
            status='error',
            title='Vault Validation Not Queued',
            message='Verify Redis and the integration-validation worker.',
            detail='No Vault Full Validation job was admitted.',
            action_url=url_for('vault.detail', instance_id=instance.id, _anchor='validation'),
            queue_feedback=not is_htmx,
        )
    if is_htmx:
        return render_template(
            'integrations/secrets_management/vault/partials/_detail_validation.html',
            instance=instance,
            validation_job=validation_job,
            operation_feedback=feedback,
        )
    return redirect(url_for('vault.detail', instance_id=instance.id, _anchor='validation'))


@vault_bp.get('/instances/<int:instance_id>/validation/status/<string:task_id>')
@permission_required('integrations.manage')
def validation_status(instance_id: int, task_id: str) -> ResponseReturnValue:
    instance = _instance_or_404(instance_id)
    snapshot = build_validation_snapshot(task_id)
    if not validate_snapshot_access(
        snapshot,
        integration_type='secrets_pki',
        integration_instance_id=instance.integration_instance_id,
    ):
        abort(404)
    content = render_template(
        'integrations/secrets_management/vault/partials/_detail_validation.html',
        instance=instance,
        validation_job=snapshot,
        operation_feedback=snapshot_feedback_for_user(snapshot, user_id=int(current_user.id)),
    )
    return validation_poll_response(content, snapshot=snapshot)


def _vault_runtime_refresh_fragment(
    instance: VaultInstance,
    *,
    runtime_job: dict[str, Any] | None,
    operation_feedback: dict[str, Any] | None = None,
) -> str:
    """Render one complete Vault runtime workspace from persisted provider evidence."""
    observation = latest_vault_runtime_observation(instance.id)
    runtime_state = runtime_observation_state_view(
        observation,
        fallback_readiness=instance.readiness_status or 'validation_required',
        fallback_compatibility_profile=instance.compatibility_profile,
        fallback_capabilities=instance.capabilities,
    )
    return render_template(
        'integrations/secrets_management/vault/partials/_detail_runtime.html',
        instance=instance,
        evidence={'runtime_job': runtime_job},
        latest_runtime_observation=observation,
        runtime_state=runtime_state,
        runtime_history=_vault_runtime_history_view(instance),
        operation_feedback=operation_feedback,
    )


@vault_bp.post('/instances/<int:instance_id>/runtime/refresh')
@permission_required('integrations.manage')
def runtime_refresh(instance_id: int) -> ResponseReturnValue:
    instance = _instance_or_404(instance_id)
    if not instance.enabled:
        abort(409)
    is_htmx = request.headers.get('HX-Request') == 'true'
    runtime_job: dict[str, Any] | None = None
    feedback: dict[str, Any] | None = None
    try:
        runtime_job, _created = enqueue_runtime_health_refresh(
            integration_type='secrets_pki',
            integration_instance_id=instance.integration_instance_id,
            requested_by_user_id=int(current_user.id),
        )
        if runtime_job and runtime_job.get('operation') != 'runtime_refresh':
            # The shared admission lock may return a conflicting Full Validation,
            # which must not be presented as a Vault runtime refresh.
            runtime_job = None
            feedback = record_operational_activity(
                user_id=int(current_user.id),
                event_type='vault_runtime_refresh_conflict',
                status='warning',
                title='Vault Runtime Refresh Deferred',
                message='Another connection validation is running. Retry after it completes.',
                action_url=url_for('vault.detail', instance_id=instance.id, _anchor='runtime'),
                queue_feedback=not is_htmx,
            )
    except (CeleryError, KombuOperationalError, OSError, RuntimeError, SQLAlchemyError, ValueError):
        logger.exception('Vault runtime refresh could not be queued.')
        feedback = record_operational_activity(
            user_id=int(current_user.id),
            event_type='vault_runtime_queue_failed',
            status='error',
            title='Vault Runtime Refresh Not Queued',
            message='Verify Redis and the integration-runtime worker.',
            detail='No Vault runtime refresh job was admitted.',
            action_url=url_for('vault.detail', instance_id=instance.id, _anchor='runtime'),
            queue_feedback=not is_htmx,
        )
    if is_htmx:
        return _vault_runtime_refresh_fragment(
            instance,
            runtime_job=runtime_job,
            operation_feedback=feedback,
        )
    return redirect(url_for('vault.detail', instance_id=instance.id, _anchor='runtime'))


@vault_bp.get('/instances/<int:instance_id>/runtime/status/<string:task_id>')
@permission_required('integrations.manage')
def runtime_refresh_status(instance_id: int, task_id: str) -> ResponseReturnValue:
    """Poll an authorized runtime worker without reloading the provider detail page."""
    instance = _instance_or_404(instance_id)
    snapshot = build_validation_snapshot(task_id)
    if (
        not validate_snapshot_access(
            snapshot,
            integration_type='secrets_pki',
            integration_instance_id=instance.integration_instance_id,
        )
        or snapshot.get('operation') != 'runtime_refresh'
    ):
        abort(404)
    content = _vault_runtime_refresh_fragment(
        instance,
        runtime_job=snapshot,
        operation_feedback=snapshot_feedback_for_user(snapshot, user_id=int(current_user.id)),
    )
    return validation_poll_response(content, snapshot=snapshot)
