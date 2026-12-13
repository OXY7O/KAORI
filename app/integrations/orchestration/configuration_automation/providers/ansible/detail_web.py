"""Committed Ansible detail and bounded local display filters."""

from typing import Any
from urllib.parse import parse_qsl, urlsplit

from flask import abort, render_template, request
from flask.typing import ResponseReturnValue
from flask_login import current_user
from werkzeug.datastructures import MultiDict

from app.common.http import htmx_target, is_htmx_request
from app.integrations.orchestration.configuration_automation.providers.ansible.preflight import (
    committed_automation_review_context,
)
from app.integrations.orchestration.configuration_automation.providers.ansible.service import (
    bound_kubernetes_targets,
    build_operation_registry,
    build_qualification_registry,
    connection_jobs,
    get_connection,
    source_validation_posture,
)
from app.platform_operations.notifications.service import get_navigation_notification_context


def _detail_request() -> tuple[bool, MultiDict[str, str]]:
    refresh = request.method == 'POST' and is_htmx_request()
    args = request.args
    if refresh:
        # Only reuse local display filters; never navigate to the supplied URL.
        try:
            args = MultiDict(parse_qsl(urlsplit(request.headers.get('HX-Current-URL', '')).query, max_num_fields=100))
        except ValueError:
            args = MultiDict()
    return refresh, args


def _render_ansible_connection_detail(
    instance_id: int, *, operation_feedback: dict[str, Any] | None = None
) -> ResponseReturnValue:
    """Render committed detail or HTMX workspace without a second source check."""
    refresh, args = _detail_request()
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
