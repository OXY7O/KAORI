"""Read-only Infrastructure Automation control-plane view (#5157)."""

from __future__ import annotations

from flask import Blueprint, abort, render_template, request
from flask.typing import ResponseReturnValue
from flask_login import current_user

from app.access.rbac.decorators import permission_required
from app.common.http import htmx_target, is_htmx_request
from app.infrastructure_automation.remote_job_review import review_enabled
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.infrastructure_automation.workspace import (
    AutomationAssetFilters,
    AutomationWorkspaceAccess,
    automation_connection_count,
    build_automation_overview,
    build_automation_workspace,
)

bp = Blueprint('infrastructure_automation', __name__)


def _selected_tab() -> str:
    tab = request.args.get('tab')
    if tab is None:
        # Preserve old inventory pagination and connection deep links.
        if any(key in request.args for key in ('asset_page', 'asset_per_page', 'asset_q', 'asset_role', 'asset_ssh')):
            tab = 'inventory'
        elif 'connection_id' in request.args:
            tab = 'lifecycle'
        elif 'q' in request.args or 'page' in request.args:
            tab = 'connections'
        else:
            tab = 'overview'
    if tab == 'runs-evidence':
        tab = 'executions'
    elif tab == 'plans':
        tab = 'lifecycle'
    return tab


def _workspace_access(tab: str, *, can_jobs: bool, can_inventory: bool) -> AutomationWorkspaceAccess:
    return AutomationWorkspaceAccess(
        can_jobs=can_jobs,
        can_inventory=can_inventory,
        actor_id=int(current_user.id)
        if tab == 'lifecycle'
        and can_inventory
        and current_user.has_permission('secrets_pki.view')
        and current_user.has_permission('secrets_pki.use_automation_credential')
        else None,
        can_prepare_runtime=tab == 'lifecycle'
        and review_enabled()
        and can_inventory
        and all(
            current_user.has_permission(permission)
            for permission in ('jobs.execute', 'secrets_pki.view', 'secrets_pki.use_automation_credential')
        ),
        can_check_access=tab == 'lifecycle'
        and local_security_review_enabled()
        and can_inventory
        and all(
            current_user.has_permission(permission)
            for permission in ('roles.manage', 'users.manage', 'secrets_pki.view')
        ),
        can_request_drafts=tab == 'lifecycle'
        and local_security_review_enabled()
        and all(
            current_user.has_permission(permission) for permission in ('roles.manage', 'users.manage', 'jobs.execute')
        ),
    )


@bp.get('/')
@permission_required('integrations.manage')
def index() -> ResponseReturnValue:
    """Review canonical source/Plan/Job/Cluster evidence without provider I/O."""
    tab = _selected_tab()
    roadmap_tabs = {'patching', 'schedules', 'compliance'}
    if tab not in {'overview', 'profiles', 'connections', 'inventory', 'lifecycle', 'executions'} | roadmap_tabs:
        abort(404)
    scoped_tabs = {'inventory', 'lifecycle', 'executions'}
    choose_scope = request.args.get('choose_scope')
    if choose_scope is not None and (choose_scope != '1' or tab not in scoped_tabs):
        abort(404)
    connection_id = request.args.get('connection_id', type=int)
    if 'connection_id' in request.args and (connection_id is None or connection_id <= 0):
        abort(404)
    can_jobs = bool(current_user.has_permission('jobs.view'))
    can_inventory = bool(current_user.has_permission('inventory.view'))
    try:
        if tab in roadmap_tabs:
            context = {
                'total_connections': automation_connection_count(),
                'selected_connection_id': None,
                'details': None,
            }
        elif tab in {'overview', 'profiles'}:
            context = build_automation_overview(can_jobs=can_jobs, can_inventory=can_inventory)
        else:
            context = build_automation_workspace(
                query=request.args.get('q', '').strip(),
                page=request.args.get('page', 1, type=int) or 1,
                per_page=request.args.get('per_page', 5, type=int) or 5,
                connection_id=connection_id,
                environment_filter=request.args.get('environment', ''),
                selection_only=tab == 'connections' or choose_scope == '1',
                assets=AutomationAssetFilters(
                    page=request.args.get('asset_page', 1, type=int) or 1,
                    per_page=request.args.get('asset_per_page', 5, type=int) or 5,
                    query=request.args.get('asset_q', '').strip(),
                    role=request.args.get('asset_role', ''),
                    ssh=request.args.get('asset_ssh', ''),
                ),
                access=_workspace_access(tab, can_jobs=can_jobs, can_inventory=can_inventory),
            )
    except ValueError:
        abort(404)
    template = (
        'infrastructure_automation/_lifecycle_workspace.html'
        if is_htmx_request()
        and htmx_target() in {'infrastructure-automation-results', 'infrastructure-automation-assets'}
        else 'infrastructure_automation/index.html'
    )
    selecting_scope = tab in scoped_tabs and (choose_scope == '1' or context['details'] is None)
    return render_template(template, active_tab=tab, selecting_scope=selecting_scope, **context)
