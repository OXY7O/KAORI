from typing import Any
from urllib.parse import parse_qsl, urlsplit

from flask import abort, current_app, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue
from flask_login import current_user
from flask_wtf.csrf import validate_csrf
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.datastructures import MultiDict
from wtforms.validators import ValidationError

from app.access.rbac.decorators import permission_required
from app.common.http import htmx_target, is_htmx_request
from app.common.kubespray_contracts import KubesprayPlanNotQualified
from app.integrations.binding_web import binding_response as _binding_response
from app.integrations.domain_service import (
    BindingRegistryFilters,
    ProviderRegistryFilters,
    build_integration_domain_page,
)
from app.integrations.observability.metrics_source.application.registration_web import (
    new_instance_response,
    test_new_instance_connection_response,
)
from app.integrations.observability.metrics_source.providers import provider_definitions
from app.integrations.orchestration.configuration_automation.frontpage import build_ansible_frontpage
from app.integrations.orchestration.configuration_automation.providers.ansible.forms import (
    AnsibleSourceConnectionForm,
    _ansible_connection_form_values,
    _ansible_registration_validation_message,
    preserve_historical_source_choices,
)
from app.integrations.orchestration.configuration_automation.providers.ansible.preflight import (
    committed_automation_review_context,
    dispatch_kubespray_plan_review,
)
from app.integrations.orchestration.configuration_automation.providers.ansible.proof import (
    issue_source_proof,
    verified_source_proof,
)
from app.integrations.orchestration.configuration_automation.providers.ansible.service import (
    SourceRevalidationDenied,
    bound_kubernetes_targets,
    build_operation_registry,
    build_qualification_registry,
    commit_source_revalidation,
    connection_jobs,
    get_connection,
    initial_ee_reference_update_allowed,
    initial_ee_reference_values_allowed,
    save_source_connection,
    source_update_allowed,
    source_update_scope,
    source_validation_posture,
    update_source_connection,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    _capsule_rbac_feedback_response as _capsule_rbac_feedback_response,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    _kubernetes_detail_context as _kubernetes_detail_context,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes as kubernetes,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes_binding_registry as kubernetes_binding_registry,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes_capability_registry as kubernetes_capability_registry,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes_capability_validate as kubernetes_capability_validate,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes_capability_validation_status as kubernetes_capability_validation_status,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes_capsule_rbac_bootstrap as kubernetes_capsule_rbac_bootstrap,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes_capsule_rbac_check as kubernetes_capsule_rbac_check,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes_detail as kubernetes_detail,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes_registry_details as kubernetes_registry_details,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes_runtime_history as kubernetes_runtime_history,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes_runtime_refresh as kubernetes_runtime_refresh,
)
from app.integrations.orchestration.container_orchestrator.routes import (
    kubernetes_runtime_refresh_status as kubernetes_runtime_refresh_status,
)
from app.integrations.origin_approval import PROVIDERS, decide_origin, list_origin_approvals
from app.integrations.overview_workspace import build_integrations_overview
from app.integrations.provider_matrix import provider_kinds
from app.integrations.route_common import integrations_bp
from app.integrations.service import (
    MetricsSourceRegistryFilters,
    build_alertmanager_page,
    build_integration_runtime_detail,
    build_metrics_source_page,
)
from app.integrations.source_control.source_control.providers.github.public_automation_source import (
    REPOSITORY,
    SOURCE_CANDIDATE_SHA,
    AutomationSourceRejected,
    verify_public_kubespray_source,
)
from app.integrations.taxonomy import get_domain_definition
from app.models.integration import IntegrationInstance
from app.platform_operations.jobs.dispatcher import JobWorkerUnavailable
from app.platform_operations.notifications.feedback import OperationalDeliveryPolicy
from app.platform_operations.notifications.service import (
    get_navigation_notification_context,
    record_operational_activity,
)


@integrations_bp.get('/')
@permission_required('integrations.manage')
def overview() -> ResponseReturnValue:
    context = build_integrations_overview(
        tab=request.args.get('tab', 'catalog').strip(),
        integration_type=request.args.get('integration_type', '').strip(),
        health=request.args.get('health', '').strip(),
        readiness=request.args.get('readiness', '').strip(),
        page=request.args.get('page', 1, type=int) or 1,
        per_page=request.args.get('per_page', 5, type=int) or 5,
    )
    is_runtime_partial = (
        is_htmx_request() and htmx_target() == 'integration-runtime-overview' and context['active_tab'] == 'runtime'
    )
    if is_runtime_partial:
        return render_template('integrations/partials/_runtime_overview.html', **context)
    return render_template('integrations/overview.html', **context)


@integrations_bp.route('/origin-approvals', methods=['GET', 'POST'])
@permission_required('integrations.manage')
@permission_required('system.manage')
def origin_approvals() -> ResponseReturnValue:
    error = None
    if request.method == 'POST':
        try:
            validate_csrf(request.form.get('csrf_token'))
            action = request.form.get('action')
            if action not in ('approve', 'revoke') or request.form.get('acknowledge') != 'yes':
                raise ValueError('Explicit network admission acknowledgement is required.')
            decide_origin(
                str(request.form.get('provider') or ''),
                str(request.form.get('origin') or ''),
                approved=action == 'approve',
                evidence_reference=str(request.form.get('evidence_reference') or ''),
            )
        except (ValueError, ValidationError, SQLAlchemyError):
            error = 'Origin decision denied. Verify exact HTTPS origin, authority and evidence.'
        else:
            return redirect(url_for('integrations.origin_approvals'))
    rows, pagination = list_origin_approvals(
        page=request.args.get('page', 1, type=int) or 1,
        per_page=5,
    )
    return render_template(
        'integrations/origin_approvals.html',
        rows=rows,
        pagination=pagination,
        providers=PROVIDERS,
        error=error,
    )


def _render_domain_page(domain_key: str) -> ResponseReturnValue:
    is_workspace_partial = is_htmx_request() and htmx_target() == 'domain-workspace'
    context = build_integration_domain_page(
        domain_key,
        active_tab=request.args.get('tab', 'registry').strip(),
        provider_filters=ProviderRegistryFilters(
            query=request.args.get('provider_q', '').strip(),
            provider_key=request.args.get('provider_key', '').strip(),
            readiness=request.args.get('provider_readiness', '').strip(),
            page=request.args.get('provider_page', 1, type=int) or 1,
            per_page=request.args.get('provider_per_page', 5, type=int) or 5,
        ),
        binding_filters=BindingRegistryFilters(
            query=request.args.get('binding_q', '').strip(),
            provider=request.args.get('binding_provider', '').strip(),
            status=request.args.get('binding_status', '').strip(),
            page=request.args.get('binding_page', 1, type=int) or 1,
            per_page=request.args.get('binding_per_page', 5, type=int) or 5,
        ),
        include_capabilities=not is_workspace_partial,
    )
    from app.integrations.secrets_management.secrets_pki.providers.openbao.service import local_provider_enabled

    context['openbao_local_enabled'] = local_provider_enabled()
    if is_workspace_partial:
        return render_template('integrations/partials/_domain_workspace.html', **context)
    return render_template('integrations/domain.html', **context)


@integrations_bp.get('/orchestration')
@permission_required('integrations.manage')
def orchestration() -> ResponseReturnValue:
    return _render_domain_page('orchestration')


@integrations_bp.get('/ansible')
@permission_required('integrations.manage')
def ansible() -> ResponseReturnValue:
    """Connection-first Ansible provider landing backed by canonical state."""
    context = build_ansible_frontpage(
        query=request.args.get('q', '').strip()[:80],
        environment=request.args.get('environment', '').strip(),
        page=request.args.get('page', 1, type=int) or 1,
        per_page=request.args.get('per_page', 5, type=int) or 5,
    )
    if is_htmx_request() and htmx_target() == 'ansible-connection-registry':
        return render_template(
            'integrations/orchestration/configuration_automation/providers/ansible/_connection_registry.html', **context
        )
    return render_template(
        'integrations/orchestration/configuration_automation/providers/ansible/frontpage.html', **context
    )


@integrations_bp.get('/ansible/profiles')
@permission_required('integrations.manage')
def ansible_choose() -> ResponseReturnValue:
    """Reusable automation profile selection; future profiles remain disabled."""
    return render_template('integrations/orchestration/configuration_automation/providers/ansible/choose.html')


def _ansible_registration_feedback(*, event_type: str, status: str, title: str, message: str) -> None:
    """Emit canonical toast/Audit; source checks must not spam Notification Deck."""
    record_operational_activity(
        user_id=int(current_user.id),
        event_type=event_type,
        status=status,
        title=title,
        message=message,
        action_url=url_for('integrations.ansible_new_connection'),
        action_label='Review Ansible Source',
        action_icon='git-commit',
        metadata={'provider': 'ansible', 'registration_phase': 'source_only', 'feedback_delivery': 'toast'},
        queue_feedback=True,
        delivery_policy=OperationalDeliveryPolicy.AUDIT_ONLY,
    )


@integrations_bp.route('/ansible/connections/new', methods=['GET', 'POST'])
@permission_required('integrations.manage')
def ansible_new_connection() -> ResponseReturnValue:
    """Register only after immutable Git source proof; use shared operational feedback."""
    return _ansible_source_form()


@integrations_bp.route('/ansible/connections/<int:instance_id>/configure', methods=['GET', 'POST'])
@permission_required('integrations.manage')
def ansible_connection_configure(instance_id: int) -> ResponseReturnValue:
    connection = get_connection(instance_id)
    if connection is None:
        abort(404)
    return _ansible_source_form(connection)


def _ansible_source_form(connection: IntegrationInstance | None = None) -> ResponseReturnValue:
    scope = source_update_scope(connection) if connection is not None else ''
    ee_reference_only = connection is not None and initial_ee_reference_update_allowed(connection)
    editable = connection is None or source_update_allowed(connection) or ee_reference_only
    form = AnsibleSourceConnectionForm(
        data=_ansible_connection_form_values(connection) if connection is not None else None
    )
    if connection is not None:
        preserve_historical_source_choices(form, _ansible_connection_form_values(connection))
    elif request.method == 'GET':
        form.repository.data = REPOSITORY
        form.revision.data = SOURCE_CANDIDATE_SHA
    proof = ''
    if request.method == 'POST':
        action = str(request.form.get('action') or '').strip()
        if connection is not None and (not editable or request.form.get('configuration_scope') != scope):
            abort(409)
        if not form.validate_on_submit():
            _ansible_registration_feedback(
                event_type='ansible_source_registration_input_rejected',
                status='warning',
                title='Ansible Source Registration Needs Attention',
                message=_ansible_registration_validation_message(form),
            )
        elif action not in {'test', 'save'}:
            _ansible_registration_feedback(
                event_type='ansible_source_registration_action_rejected',
                status='warning',
                title='Ansible Registration Action Rejected',
                message='Use Validate Source before saving this connection.',
            )
        else:
            try:
                values = form.to_input()
                if (
                    ee_reference_only
                    and connection is not None
                    and not initial_ee_reference_values_allowed(connection, values)
                ):
                    raise ValueError('Only the initial EE reference may change.')
            except ValueError:
                _ansible_registration_feedback(
                    event_type='ansible_source_registration_policy_rejected',
                    status='warning',
                    title='Ansible Source Policy Rejected',
                    message=(
                        'Only the initial Execution Environment digest may change for this registered-host connection.'
                        if ee_reference_only
                        else 'The automation profile, Git source or version does not match the reviewed candidate.'
                    ),
                )
            else:
                if action == 'test':
                    try:
                        evidence = verify_public_kubespray_source(values.repository, values.revision)
                        proof = issue_source_proof(values, evidence, int(current_user.id), scope=scope)
                    except (AutomationSourceRejected, ValueError):
                        _ansible_registration_feedback(
                            event_type='ansible_source_validation_failed',
                            status='error',
                            title='Ansible Source Validation Failed',
                            message='Unable to verify the reviewed Git source. Check the approved revision and retry.',
                        )
                    else:
                        _ansible_registration_feedback(
                            event_type='ansible_source_validation_checked',
                            status='success',
                            title='Ansible Source Validated',
                            message='Git objects and version policy match the reviewed candidate. '
                            'Host and cluster readiness remain blocked.',
                        )
                else:
                    evidence = verified_source_proof(
                        str(form.source_test_proof.data or ''), values, int(current_user.id), scope=scope
                    )
                    if evidence is None:
                        _ansible_registration_feedback(
                            event_type='ansible_source_registration_proof_rejected',
                            status='warning',
                            title='Ansible Source Verification Required',
                            message='Re-run Validate Source after changes; a current proof is required to register.',
                        )
                    else:
                        try:
                            if connection is None:
                                connection = save_source_connection(values, evidence=evidence)
                            else:
                                connection = update_source_connection(
                                    connection.id,
                                    values,
                                    evidence=evidence,
                                    expected_scope=scope,
                                    user_id=int(current_user.id),
                                )
                        except SQLAlchemyError:
                            current_app.logger.exception('Ansible source connection registration failed.')
                            _ansible_registration_feedback(
                                event_type='ansible_source_registration_failed',
                                status='error',
                                title='Ansible Source Registration Failed',
                                message='Unable to commit the connection. Review the registry and retry.',
                            )
                        except ValueError as exc:
                            duplicate = str(exc) == 'An automation connection with this name already exists.'
                            _ansible_registration_feedback(
                                event_type='ansible_source_registration_rejected',
                                status='warning',
                                title='Ansible Source Registration Rejected',
                                message=(
                                    'An automation connection with this name already exists. Choose another name.'
                                    if duplicate
                                    else 'Configuration changed, has dependent evidence, or failed source policy. '
                                    'Reload the connection and review before retrying.'
                                ),
                            )
                        else:
                            record_operational_activity(
                                user_id=int(current_user.id),
                                event_type=(
                                    'ansible_source_connection_updated'
                                    if scope
                                    else 'ansible_source_connection_registered'
                                ),
                                status='success',
                                title='Ansible Source Connection Updated'
                                if scope
                                else 'Ansible Source Connection Registered',
                                message='Git source was checked; remote execution and provider readiness are not enabled.',
                                action_url=url_for('integrations.ansible_connection_detail', instance_id=connection.id),
                                action_label='Open Ansible Connection',
                                action_icon='workflow',
                                metadata={'provider': 'ansible', 'instance_id': connection.id},
                                queue_feedback=True,
                            )
                            return redirect(
                                url_for('integrations.ansible_connection_detail', instance_id=connection.id)
                            )
    return render_template(
        'integrations/orchestration/configuration_automation/providers/ansible/form.html',
        form=form,
        source_test_proof=proof,
        configure_mode=connection is not None,
        edit_allowed=editable,
        ee_reference_only=ee_reference_only,
        configuration_scope=scope,
        approved_source_revision=SOURCE_CANDIDATE_SHA,
        connection=connection,
        notification_context=get_navigation_notification_context(user_id=int(current_user.id)),
    )


@integrations_bp.get('/ansible/connections/<int:instance_id>')
@permission_required('integrations.manage')
def ansible_connection_detail(instance_id: int) -> ResponseReturnValue:
    """Four reusable provider tabs; only committed facts, no host/provider calls."""
    return _render_ansible_connection_detail(instance_id)


def _render_ansible_connection_detail(
    instance_id: int, *, operation_feedback: dict[str, Any] | None = None
) -> ResponseReturnValue:
    """Render committed detail or HTMX workspace without a second source check."""
    refresh = request.method == 'POST' and is_htmx_request()
    args = request.args
    if refresh:
        # Only reuse local display filters; never navigate to the supplied URL.
        try:
            args = MultiDict(parse_qsl(urlsplit(request.headers.get('HX-Current-URL', '')).query, max_num_fields=100))
        except ValueError:
            args = MultiDict()
    connection = get_connection(instance_id)
    if connection is None:
        abort(404)
    source_posture = source_validation_posture(connection)
    review_context = committed_automation_review_context(connection)
    operation_registry = build_operation_registry(
        source_posture,
        review_context=review_context,
        query=args.get('capability_q', ''),
        page=args.get('capability_page', 1, type=int) or 1,
        per_page=args.get('capability_per_page', 5, type=int) or 5,
    )
    if not refresh and is_htmx_request() and htmx_target() == 'ansible-operation-registry':
        return render_template(
            'integrations/orchestration/configuration_automation/providers/ansible/_capability_registry.html',
            connection=connection,
            source_posture=source_posture,
            **review_context,
            operation_registry=operation_registry,
        )
    qualification_registries = {
        f'{view}_registry': build_qualification_registry(
            review_context,
            view=view,
            query=args.get(f'{view}_q', ''),
            page=args.get(f'{view}_page', 1, type=int) or 1,
            per_page=args.get(f'{view}_per_page', 5, type=int) or 5,
        )
        for view in ('preflight', 'compatibility')
    }
    if (
        not refresh
        and is_htmx_request()
        and htmx_target()
        in (
            'ansible-preflight-registry',
            'ansible-compatibility-registry',
        )
    ):
        view = 'preflight' if htmx_target() == 'ansible-preflight-registry' else 'compatibility'
        return render_template(
            'integrations/orchestration/configuration_automation/providers/ansible/_qualification_registry.html',
            view=view,
            registry=qualification_registries[f'{view}_registry'],
            connection=connection,
            source=connection.metadata_json or {},
            **review_context,
        )
    if refresh:
        return render_template(
            'integrations/orchestration/configuration_automation/providers/ansible/_validation_response.html',
            validation_view=args.get('validation_view', 'capabilities'),
            operation_feedback=operation_feedback,
            notification_context=get_navigation_notification_context(user_id=int(current_user.id)),
            connection=connection,
            source=connection.metadata_json or {},
            source_posture=source_posture,
            operation_registry=operation_registry,
            **qualification_registries,
            **review_context,
            can_generate_review_plan=bool(
                connection.enabled and getattr(current_user, 'has_permission', lambda _: False)('jobs.execute')
            ),
        )
    jobs, pagination = connection_jobs(
        connection,
        page=args.get('page', 1, type=int) or 1,
        per_page=args.get('per_page', 5, type=int) or 5,
    )
    inventory_targets, inventory_pagination = bound_kubernetes_targets(
        connection,
        page=args.get('inventory_page', 1, type=int) or 1,
        per_page=args.get('inventory_per_page', 5, type=int) or 5,
    )
    template = (
        'integrations/orchestration/configuration_automation/providers/ansible/_detail_inventory.html'
        if is_htmx_request() and htmx_target() == 'ansible-inventory-registry'
        else 'integrations/orchestration/configuration_automation/providers/ansible/detail.html'
    )
    if is_htmx_request() and htmx_target() == 'ansible-validation-content':
        template = (
            'integrations/orchestration/configuration_automation/providers/ansible/_validation_content_response.html'
        )
    return render_template(
        template,
        validation_view=args.get('validation_view', 'capabilities'),
        operation_feedback=operation_feedback,
        connection=connection,
        source=connection.metadata_json or {},
        source_posture=source_posture,
        operation_registry=operation_registry,
        **qualification_registries,
        **review_context,
        can_generate_review_plan=bool(
            connection.enabled and getattr(current_user, 'has_permission', lambda _: False)('jobs.execute')
        ),
        jobs=jobs,
        pagination=pagination,
        inventory_targets=inventory_targets,
        inventory_pagination=inventory_pagination,
    )


@integrations_bp.post('/ansible/connections/<int:instance_id>/plan-review')
@permission_required('integrations.manage')
@permission_required('jobs.execute')
def ansible_plan_review(instance_id: int) -> ResponseReturnValue:
    """Dispatch only DB-backed, non-mutating Plan review; no Kubernetes Run."""
    connection = get_connection(instance_id)
    if connection is None:
        abort(404)
    try:
        validate_csrf(str(request.form.get('csrf_token') or ''))
    except ValidationError:
        abort(400)

    return_to_lifecycle = request.form.get('return_to') == 'kubernetes_lifecycle'
    try:
        job, created = dispatch_kubespray_plan_review(connection, user_id=int(current_user.id))
    except (KubesprayPlanNotQualified, JobWorkerUnavailable):
        status = 'warning'
        event_type = 'ansible_kubespray_plan_review_blocked'
        title = 'Kubespray Plan Review Blocked'
        message = 'Source, host preflight or plan worker is not qualified. No operation was dispatched.'
    except SQLAlchemyError:
        current_app.logger.exception('Kubespray Plan review dispatch failed.')
        status = 'error'
        event_type = 'ansible_kubespray_plan_review_failed'
        title = 'Kubespray Plan Review Failed'
        message = 'Unable to record the review-only Plan job. No cluster mutation was authorized.'
    else:
        status = 'info'
        event_type = 'ansible_kubespray_plan_review_queued'
        title = 'Kubespray Plan Review Queued'
        message = (
            (
                'Review-only Plan is queued in Jobs & Executions; independent approval '
                'and cluster operations remain blocked.'
            )
            if created
            else 'A review-only Plan job already exists; no duplicate dispatch was created.'
        )
        # No JobExecution identifier or secret is needed in toast metadata.
        del job

    record_operational_activity(
        user_id=int(current_user.id),
        event_type=event_type,
        status=status,
        title=title,
        message=message,
        action_url=(
            url_for(
                'platform_operations.infrastructure_automation.index', tab='executions', connection_id=connection.id
            )
            if return_to_lifecycle
            else url_for('integrations.ansible_connection_detail', instance_id=connection.id) + '#runtime'
        ),
        action_label='Review Jobs',
        action_icon='clipboard-list',
        metadata={'provider': 'ansible', 'instance_id': connection.id, 'feedback_delivery': 'toast'},
        queue_feedback=True,
        delivery_policy=OperationalDeliveryPolicy.AUDIT_ONLY,
    )
    if return_to_lifecycle:
        return redirect(
            url_for('platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection.id)
        )
    return redirect(
        url_for(
            'integrations.ansible_connection_detail',
            instance_id=connection.id,
            tab='validation',
            validation_view='preflight',
        )
        + '#validation'
    )


@integrations_bp.post('/ansible/connections/<int:instance_id>/validate-source')
@permission_required('integrations.manage')
def ansible_revalidate_source(instance_id: int) -> ResponseReturnValue:
    """Re-read only approved GitHub objects; never execute Ansible or probe hosts."""
    from flask_login import current_user

    connection = get_connection(instance_id)
    if connection is None:
        abort(404)
    try:
        validate_csrf(str(request.form.get('csrf_token') or ''))
    except ValidationError:
        abort(400)
    values = connection.metadata_json or {}
    try:
        evidence = verify_public_kubespray_source(
            str(values.get('source_repository') or ''), str(values.get('source_sha') or '')
        )
    except AutomationSourceRejected:
        source_validation = {
            'status': 'blocked',
            'operation_authorized': False,
            'checked_files': 0,
        }
        state = 'warning'
        message = 'Pinned source could not be reverified. Remote execution remains blocked.'
    else:
        source_validation = evidence.as_dict()
        state = 'success'
        message = 'Git source files reverified. Host access and execution remain blocked.'
    event_type = 'ansible_source_revalidated'
    try:
        commit_source_revalidation(connection, evidence=source_validation)
    except SourceRevalidationDenied as exc:
        state = 'warning'
        message = str(exc)
        event_type = 'ansible_source_revalidation_blocked'
    feedback = record_operational_activity(
        user_id=int(current_user.id),
        event_type=event_type,
        status=state,
        title='Ansible Source Validation',
        message=message,
        action_url=url_for('integrations.ansible_connection_detail', instance_id=instance_id) + '#validation',
        action_label='Review Validation',
        action_icon='scan-search',
        metadata={'provider': 'ansible', 'instance_id': instance_id},
        queue_feedback=not is_htmx_request(),
    )
    if is_htmx_request():
        return _render_ansible_connection_detail(instance_id, operation_feedback=feedback)
    return redirect(url_for('integrations.ansible_connection_detail', instance_id=instance_id) + '#validation')


@integrations_bp.get('/observability')
@permission_required('integrations.manage')
def observability() -> ResponseReturnValue:
    return _render_domain_page('observability')


@integrations_bp.get('/storage')
@permission_required('integrations.manage')
def storage() -> ResponseReturnValue:
    return _render_domain_page('storage')


@integrations_bp.get('/registry')
@permission_required('integrations.manage')
def registry() -> ResponseReturnValue:
    return _render_domain_page('registry')


@integrations_bp.get('/secrets-management')
@permission_required('integrations.manage')
def secrets_management() -> ResponseReturnValue:
    return _render_domain_page('secrets_management')


@integrations_bp.get('/source-control')
@permission_required('integrations.manage')
def source_control() -> ResponseReturnValue:
    return _render_domain_page('source_control')


# The provider matrix defines which implementations may register; destinations
# remain provider-owned routes, never a second KAORI registration implementation.
_PROVIDER_REGISTRATION_ENDPOINTS = {
    ('container_orchestrator', 'kubernetes'): 'cluster.add_cluster',
    ('configuration_automation', 'ansible'): 'integrations.ansible_choose',
    ('alert_source', 'alertmanager'): 'alertmanager.new_instance',
    ('object_storage', 'minio'): 'minio.new_instance',
    ('registry', 'harbor'): 'harbor.new_instance',
    ('secrets_pki', 'vault'): 'vault.new_instance',
    ('secrets_pki', 'openbao'): 'openbao.new_instance',
    ('source_control', 'github'): 'github_source.new_connection',
}


@integrations_bp.get('/providers/<string:integration_type>')
@permission_required('integrations.manage')
def choose_integration_provider(integration_type: str) -> ResponseReturnValue:
    """Select an admitted provider before entering its owned registration form."""
    if integration_type == 'metrics_source':
        return redirect(url_for('integrations.select_metrics_source_provider'))

    kinds = sorted(provider_kinds(integration_type), key=lambda kind: (not kind.available, kind.label.casefold()))
    if not kinds:
        abort(404)

    from app.integrations.secrets_management.secrets_pki.providers.openbao.service import local_provider_enabled

    domain = get_domain_definition(kinds[0].domain_key)
    providers = [
        {
            'key': kind.key,
            'label': kind.label,
            'adapter': (
                'Not implemented'
                if kind.adapter_key == 'not_implemented'
                else kind.adapter_key.replace('_', ' ').title()
            ),
            'protocol': ('Not defined' if kind.protocol == 'not_defined' else kind.protocol.replace('_', ' ').upper()),
            'lifecycle': kind.lifecycle,
            'available': kind.available,
            'registration_url': (
                url_for(_PROVIDER_REGISTRATION_ENDPOINTS[(kind.integration_type, kind.key)])
                if kind.available
                and (kind.integration_type, kind.key) in _PROVIDER_REGISTRATION_ENDPOINTS
                and (kind.key != 'openbao' or local_provider_enabled())
                else None
            ),
        }
        for kind in kinds
    ]
    return render_template(
        'integrations/provider_selector.html',
        domain=domain,
        integration_type=integration_type,
        providers=providers,
        available_count=sum(bool(provider['registration_url']) for provider in providers),
    )


@integrations_bp.get('/runtime/<string:detail_key>/details')
@permission_required('integrations.manage')
def runtime_overview_details(detail_key: str) -> ResponseReturnValue:
    integration_type, separator, instance_id = detail_key.partition(':')
    if not separator or not integration_type or not instance_id:
        abort(404)
    detail = build_integration_runtime_detail(integration_type, instance_id)
    if detail is None:
        abort(404)
    return render_template(
        'integrations/partials/_runtime_overview_modal.html',
        detail=detail,
    )


@integrations_bp.get('/observability/metrics-sources/new')
@permission_required('integrations.manage')
def select_metrics_source_provider() -> ResponseReturnValue:
    # Keep provider-specific capability definitions authoritative while reusing
    # the same admitted/planned registration contract as other Integrations.
    admitted_kinds = {kind.key: kind for kind in provider_kinds('metrics_source')}
    providers = [
        {
            'key': provider.key,
            'label': provider.label,
            'description': provider.description,
            'icon': provider.icon,
            'adapter_key': provider.adapter_key,
            'query_language': provider.query_language,
            'adapter': provider.adapter_key.replace('_', ' ').title(),
            'protocol': provider.query_language.upper(),
            'secondary_label': 'Query Language',
            'lifecycle': admitted_kinds[provider.key].lifecycle,
            'registration_url': (
                url_for('integrations.register_metrics_source', provider_key=provider.key)
                if admitted_kinds[provider.key].available
                else None
            ),
        }
        for provider in provider_definitions()
    ]
    return render_template(
        'integrations/observability/metrics_source/provider_selector.html',
        domain=get_domain_definition('observability'),
        integration_type='metrics_source',
        providers=providers,
        available_count=sum(bool(provider['registration_url']) for provider in providers),
        guide_title='Metrics Provider Selection',
        guide_text=(
            'Metrics adapters define protocol, query language, validation and query horizon. '
            'KAORI manages connection evidence and qualified consumer routing.'
        ),
    )


@integrations_bp.route('/observability/metrics-sources/<string:provider_key>/new', methods=['GET', 'POST'])
@permission_required('integrations.manage')
def register_metrics_source(provider_key: str) -> ResponseReturnValue:
    return new_instance_response(provider_key=provider_key)


@integrations_bp.post('/observability/metrics-sources/<string:provider_key>/test-connection')
@permission_required('integrations.manage')
def test_metrics_source(provider_key: str) -> ResponseReturnValue:
    return test_new_instance_connection_response(provider_key=provider_key)


@integrations_bp.get('/observability/metrics-sources')
@permission_required('integrations.manage')
def metrics_sources() -> ResponseReturnValue:
    context = build_metrics_source_page(
        filters=MetricsSourceRegistryFilters(
            query=request.args.get('q', '').strip(),
            provider_key=request.args.get('provider_key', '').strip(),
            compatibility=request.args.get('compatibility', '').strip(),
            readiness=request.args.get('readiness', '').strip(),
            page=request.args.get('page', 1, type=int) or 1,
            per_page=request.args.get('per_page', 5, type=int) or 5,
        ),
        tab=request.args.get('tab', 'coverage').strip(),
        coverage_query=request.args.get('coverage_q', '').strip(),
        coverage_environment=request.args.get('coverage_environment', '').strip(),
        coverage_status=request.args.get('coverage_status', '').strip(),
        coverage_page=request.args.get('coverage_page', 1, type=int) or 1,
        coverage_per_page=request.args.get('coverage_per_page', 5, type=int) or 5,
    )
    if request.headers.get('HX-Request') == 'true':
        target = request.headers.get('HX-Target')
        if target == 'integration-coverage':
            return render_template('integrations/partials/_coverage_card.html', **context)
        if target == 'metrics-source-coverage-content':
            return render_template('integrations/partials/_coverage_content.html', **context)
        if target == 'metrics-source-inventory-card':
            return render_template(
                'integrations/observability/metrics_source/partials/_instance_inventory.html', **context
            )
        return render_template('integrations/observability/metrics_source/partials/_inventory_content.html', **context)
    return render_template('integrations/observability/metrics_source/frontpage.html', **context)


@integrations_bp.get('/alertmanager')
@permission_required('integrations.manage')
def alertmanager() -> ResponseReturnValue:
    context = build_alertmanager_page(
        query=request.args.get('q', '').strip(),
        compatibility=request.args.get('compatibility', '').strip(),
        readiness=request.args.get('readiness', '').strip(),
        tab=request.args.get('tab', 'coverage').strip(),
        page=request.args.get('page', 1, type=int) or 1,
        per_page=request.args.get('per_page', 5, type=int) or 5,
        coverage_query=request.args.get('coverage_q', '').strip(),
        coverage_environment=request.args.get('coverage_environment', '').strip(),
        coverage_status=request.args.get('coverage_status', '').strip(),
        coverage_page=request.args.get('coverage_page', 1, type=int) or 1,
        coverage_per_page=request.args.get('coverage_per_page', 5, type=int) or 5,
    )
    if request.headers.get('HX-Request') == 'true':
        target = request.headers.get('HX-Target')
        if target == 'integration-coverage':
            return render_template('integrations/partials/_coverage_card.html', **context)
        if target == 'alertmanager-coverage-content':
            return render_template('integrations/partials/_coverage_content.html', **context)
        if target == 'alertmanager-inventory-card':
            return render_template(
                'integrations/observability/alert_source/providers/alertmanager/partials/_inventory_card.html',
                **context,
            )
        return render_template(
            'integrations/observability/alert_source/providers/alertmanager/partials/_inventory_content.html', **context
        )
    return render_template('integrations/observability/alert_source/providers/alertmanager/frontpage.html', **context)


@integrations_bp.route('/metrics-sources/bind', methods=['GET', 'POST'])
@permission_required('integrations.manage')
def bind_metrics_source() -> ResponseReturnValue:
    scope_key = request.values.get('scope_key', '').strip()
    if not scope_key:
        abort(400)
    return _binding_response('metrics_source', scope_key=scope_key)


@integrations_bp.route('/alertmanager/bind', methods=['GET', 'POST'])
@permission_required('integrations.manage')
def bind_alertmanager_source() -> ResponseReturnValue:
    scope_key = request.values.get('scope_key', '').strip()
    if not scope_key:
        abort(400)
    return _binding_response('alert_source', scope_key=scope_key)
