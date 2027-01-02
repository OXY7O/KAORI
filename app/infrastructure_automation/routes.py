"""Read-only Infrastructure Automation control-plane view (#5157)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import cast

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue
from flask_login import current_user, login_fresh

from app.access.authentication.mfa.service import has_recent_kaori_admission
from app.access.rbac.decorators import permission_required
from app.access.rbac.policy import is_local_break_glass
from app.common.http import htmx_target, is_htmx_request
from app.common.navigation import BreadcrumbItem, build_navigation_breadcrumb
from app.extensions.db import db
from app.infrastructure_automation.host_access_binding import reference_confirmation_ref
from app.infrastructure_automation.inventory_maker_identity import preview_for_return
from app.infrastructure_automation.issuer_setup_review import setup_review_posture
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.plan_approval import plan_acknowledgement_posture
from app.infrastructure_automation.preflight_identity import read_preflight_confirmation
from app.infrastructure_automation.remote_job_review import review_enabled
from app.infrastructure_automation.security_review import local_security_review_enabled
from app.infrastructure_automation.workspace import (
    automation_connection_count,
    build_automation_overview,
    build_automation_workspace,
)
from app.models.integration import IntegrationInstance
from app.models.user import User
from app.secrets_pki.issuer_web import (
    issuer_enrollment_entry_available,
    issuer_preparation_response,
    issuer_receipt_status_response,
    issuer_setup_entry,
    local_issuer_setup_review_scope,
    render_issuer_receipt_status,
)

bp = Blueprint('infrastructure_automation', __name__)


@bp.get('/')
@permission_required('integrations.manage')
def index() -> ResponseReturnValue:
    """Review canonical source/Plan/Job/Cluster evidence without provider I/O."""
    tab = request.args.get('tab')
    if tab is None:
        # Preserve old inventory pagination and connection deep links.
        if any(key in request.args for key in ('asset_page', 'asset_per_page', 'asset_q', 'asset_role', 'asset_ssh')):
            tab = 'inventory'
        elif any(
            key in request.args
            for key in ('access_page', 'access_per_page', 'access_q', 'access_role', 'access_reference')
        ):
            tab = 'lifecycle'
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
    roadmap_tabs = {'patching', 'schedules', 'compliance'}
    if tab not in {'overview', 'profiles', 'connections', 'inventory', 'lifecycle', 'executions'} | roadmap_tabs:
        abort(404)
    scoped_tabs = {'inventory', 'lifecycle', 'executions'}
    choose_scope = request.args.get('choose_scope')
    review_plan = request.args.get('review_plan')
    if review_plan is not None and (tab != 'lifecycle' or re.fullmatch(r'[a-f0-9]{64}', review_plan) is None):
        abort(404)
    if choose_scope is not None and (choose_scope != '1' or tab not in scoped_tabs):
        abort(404)
    connection_id = request.args.get('connection_id', type=int)
    if 'connection_id' in request.args and (connection_id is None or connection_id <= 0):
        abort(404)
    credential_evidence_open = request.args.get('credential_evidence') is not None
    if credential_evidence_open and (
        set(request.args) != {'tab', 'connection_id', 'credential_evidence'}
        or request.args.getlist('tab') != ['plans']
        or request.args.getlist('credential_evidence') != ['1']
        or connection_id is None
        or len(request.args.getlist('connection_id')) != 1
        or not local_security_review_enabled()
        or not all(
            current_user.has_permission(key)
            for key in (
                'inventory.view',
                'secrets_pki.view',
                'secrets_pki.use_automation_credential',
                'jobs.execute',
                'roles.manage',
                'users.manage',
            )
        )
    ):
        abort(404)
    inventory_confirm_ref = request.args.get('inventory_confirm_ref')
    if inventory_confirm_ref is not None and (
        tab != 'inventory'
        or request.args.getlist('tab') != ['inventory']
        or connection_id is None
        or len(request.args.getlist('connection_id')) != 1
        or len(request.args.getlist('inventory_confirm_ref')) != 1
        or re.fullmatch(r'[a-f0-9]{64}', inventory_confirm_ref) is None
        or any(
            key in request.args
            for key in (
                'choose_scope',
                'review_plan',
                'runtime_review',
                'runtime_review_ref',
                'technical_review',
                'review_ref',
                'access_reference_host',
                'access_reference_ref',
                'ssh_import_event',
                'ssh_import_ref',
                'review_event',
                'preflight_ref',
            )
        )
        or is_htmx_request()
    ):
        abort(404)
    preflight_ref = request.args.get('preflight_ref')
    if preflight_ref is not None and (
        tab != 'lifecycle'
        or connection_id is None
        or len(request.args.getlist('connection_id')) != 1
        or len(request.args.getlist('preflight_ref')) != 1
        or re.fullmatch(r'[a-f0-9]{64}', preflight_ref) is None
        or any(
            key in request.args
            for key in (
                'choose_scope',
                'review_plan',
                'runtime_review',
                'runtime_review_ref',
                'technical_review',
                'review_ref',
                'access_reference_host',
                'access_reference_ref',
                'ssh_import_event',
                'ssh_import_ref',
                'review_event',
            )
        )
    ):
        abort(404)
    runtime_review = request.args.get('runtime_review')
    runtime_review_ref = request.args.get('runtime_review_ref')
    if (runtime_review is not None or runtime_review_ref is not None) and (
        runtime_review != '1'
        or tab != 'lifecycle'
        or connection_id is None
        or choose_scope is not None
        or review_plan is not None
        or request.args.get('ssh_import_event') is not None
        or request.args.get('review_event') is not None
        or len(request.args.getlist('connection_id')) != 1
        or len(request.args.getlist('runtime_review')) != 1
        or len(request.args.getlist('runtime_review_ref')) > 1
        or (runtime_review_ref is not None and re.fullmatch(r'[a-f0-9]{64}', runtime_review_ref) is None)
    ):
        abort(404)
    technical_review = request.args.get('technical_review')
    technical_review_ref = request.args.get('review_ref')
    if (technical_review is not None or technical_review_ref is not None) and (
        technical_review != '1'
        or tab != 'lifecycle'
        or connection_id is None
        or choose_scope is not None
        or runtime_review is not None
        or review_plan is not None
        or len(request.args.getlist('connection_id')) != 1
        or any(
            key in request.args
            for key in (
                'ssh_import_event',
                'review_event',
                'access_reference_host',
                'access_reference_ref',
                'runtime_review_ref',
            )
        )
        or len(request.args.getlist('technical_review')) != 1
        or len(request.args.getlist('review_ref')) > 1
        or (technical_review_ref is not None and re.fullmatch(r'[a-f0-9]{64}', technical_review_ref) is None)
    ):
        abort(404)
    access_reference_host = request.args.get('access_reference_host')
    access_reference_ref = request.args.get('access_reference_ref')
    if (access_reference_host is not None or access_reference_ref is not None) and (
        access_reference_host is None
        or re.fullmatch(r'[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}', access_reference_host) is None
        or tab != 'lifecycle'
        or connection_id is None
        or len(request.args.getlist('connection_id')) != 1
        or len(request.args.getlist('access_reference_host')) != 1
        or len(request.args.getlist('access_reference_ref')) > 1
        or (access_reference_ref is not None and re.fullmatch(r'[a-f0-9]{64}', access_reference_ref) is None)
        or any(
            key in request.args
            for key in (
                'choose_scope',
                'review_plan',
                'runtime_review',
                'runtime_review_ref',
                'technical_review',
                'review_ref',
                'ssh_import_event',
                'review_event',
            )
        )
        or not local_security_review_enabled()
        or not all(current_user.has_permission(key) for key in ('inventory.view', 'secrets_pki.view'))
    ):
        abort(404)
    if access_reference_host is not None and not reference_confirmation_ref(
        connection_id, access_reference_host, current_user
    ):
        # The selected host was linked/removed or is no longer eligible. Never switch targets.
        return redirect(
            url_for('platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id),
            code=303,
        )
    can_jobs = bool(current_user.has_permission('jobs.view'))
    can_inventory = bool(current_user.has_permission('inventory.view'))
    ssh_import_event = request.args.get('ssh_import_event')
    ssh_import_ref = request.args.get('ssh_import_ref')
    if (ssh_import_event is not None or ssh_import_ref is not None) and (
        tab != 'lifecycle'
        or connection_id is None
        or ssh_import_event is None
        or len(request.args.getlist('connection_id')) != 1
        or len(request.args.getlist('ssh_import_event')) != 1
        or len(request.args.getlist('ssh_import_ref')) > 1
        or re.fullmatch(r'[1-9][0-9]{0,17}', ssh_import_event) is None
        or (ssh_import_ref is not None and re.fullmatch(r'[a-f0-9]{64}', ssh_import_ref) is None)
        or any(
            key in request.args
            for key in (
                'choose_scope',
                'review_plan',
                'runtime_review',
                'runtime_review_ref',
                'technical_review',
                'review_ref',
                'access_reference_host',
                'access_reference_ref',
                'review_event',
            )
        )
        or not can_inventory
        or not current_user.has_permission('secrets_pki.view')
        or not local_security_review_enabled()
        or not is_local_break_glass(cast(User, current_user))
        or current_user.username != 'super'
    ):
        abort(404)
    review_event = request.args.get('review_event')
    if review_event is not None and (
        tab != 'inventory'
        or connection_id is None
        or choose_scope is not None
        or re.fullmatch(r'[1-9][0-9]{0,17}', review_event) is None
        or not can_inventory
        or not local_security_review_enabled()
        or not is_local_break_glass(cast(User, current_user))
    ):
        abort(404)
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
                asset_page=request.args.get('asset_page', 1, type=int) or 1,
                asset_per_page=request.args.get('asset_per_page', 5, type=int) or 5,
                asset_query=request.args.get('asset_q', '').strip(),
                asset_role=request.args.get('asset_role', ''),
                asset_ssh=request.args.get('asset_ssh', ''),
                access_page=request.args.get('access_page', 1, type=int) or 1,
                access_per_page=request.args.get('access_per_page', 5, type=int) or 5,
                access_query=request.args.get('access_q', '').strip(),
                access_role=request.args.get('access_role', ''),
                access_reference=request.args.get('access_reference', ''),
                can_jobs=can_jobs,
                can_inventory=can_inventory,
                can_generate_plan=tab == 'lifecycle' and bool(current_user.has_permission('jobs.execute')),
                access_actor_id=int(current_user.id)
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
                    current_user.has_permission(permission)
                    for permission in ('roles.manage', 'users.manage', 'jobs.execute')
                ),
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
    details = context['details']
    if (review_event is not None or ssh_import_event is not None) and (
        details is None
        or details['connection'].id != connection_id
        or not is_source_only_inventory_preparation(details['connection'])
    ):
        abort(404)
    if tab == 'inventory' and details is not None:
        if (
            can_inventory
            and local_security_review_enabled()
            and is_source_only_inventory_preparation(details['connection'])
        ):
            details['inventory_preview_available'] = True
    inventory_check_fallback = None
    if inventory_confirm_ref is not None:
        if (
            details is None
            or details['connection'].id != connection_id
            or not details.get('inventory_preview_available')
        ):
            abort(404)
        inventory_check_fallback = preview_for_return(
            connection_id,
            inventory_confirm_ref,
            current_user,
            fresh=login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC)),
        )
    if tab == 'lifecycle' and details is not None:
        details['issuer_setup_available'] = issuer_setup_entry()
        issuer_scope = local_issuer_setup_review_scope()
        if issuer_scope is not None:
            setup = setup_review_posture(details['connection'], issuer_scope, current_user)
            if setup and (setup['can_approve'] or setup['can_verify']):
                setup['recent_sign_in_required'] = not (
                    login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC))
                )
            if setup and setup['state'] == 'verified' and setup['receipt_verified']:
                setup['enrollment_entry_available'] = issuer_enrollment_entry_available(issuer_scope)
            details['issuer_setup_review'] = setup

    if (
        tab == 'lifecycle'
        and details is not None
        and can_inventory
        and local_security_review_enabled()
        and current_user.has_permission('jobs.execute')
    ):
        details['plan_acknowledgement'] = plan_acknowledgement_posture(
            connection=details['connection'], plan=details['plan'], actor_id=int(current_user.id), now=datetime.now(UTC)
        )
        details['plan_acknowledgement_fresh'] = login_fresh() and has_recent_kaori_admission(
            cast(User, current_user), now=datetime.now(UTC)
        )
    if (
        tab == 'lifecycle'
        and details is not None
        and can_inventory
        and review_enabled()
        and all(
            current_user.has_permission(key)
            for key in (
                'jobs.execute',
                'secrets_pki.view',
                'secrets_pki.use_automation_credential',
            )
        )
        and details['connection'].environment in ('development', 'testing', 'laboratory', 'sandbox')
        and details['connection'].lifecycle_status == 'active'
    ):
        fresh = login_fresh() and has_recent_kaori_admission(cast(User, current_user), now=datetime.now(UTC))
        can_review = details['connection'].enabled is True
        confirmation = (
            read_preflight_confirmation(details['connection'].id, current_user) if not fresh or preflight_ref else None
        )
        details['preflight_ui'] = {
            'fresh': fresh,
            'can_review': confirmation.can_review if confirmation else can_review,
            'confirm_ref': confirmation.ref if confirmation and not fresh else None,
            'review_changed': bool(preflight_ref and (confirmation is None or confirmation.ref != preflight_ref)),
        }
    if preflight_ref is not None and (
        details is None or details['connection'].id != connection_id or 'preflight_ui' not in details
    ):
        abort(404)
    if (
        details is not None
        and review_plan is not None
        and (details['plan']['state'] != 'current_for_review' or details['plan'].get('plan_fingerprint') != review_plan)
    ):
        details['inbox_plan_changed'] = True
        details.pop('plan_acknowledgement', None)
    if (
        tab == 'lifecycle'
        and details is not None
        and can_jobs
        and can_inventory
        and local_security_review_enabled()
        and review_enabled()
        and all(
            current_user.has_permission(key)
            for key in (
                'jobs.execute',
                'secrets_pki.view',
                'secrets_pki.use_automation_credential',
            )
        )
        and details['connection'].environment == 'development'
        and details['connection'].lifecycle_status == 'active'
        and is_source_only_inventory_preparation(details['connection'])
        and details.get('remote_review')
    ):
        details['combined_review_ui'] = True
    technical_review_open = technical_review == '1'
    if technical_review_open and (
        details is None or details['connection'].id != connection_id or not details.get('combined_review_ui')
    ):
        abort(404)
    if technical_review_open:
        # Existing canonical links (including identity confirmation and Inbox)
        # now arrive on a standalone page, with the exact same scope guards.
        template = 'infrastructure_automation/remote_preflight_checker.html'
        context['navigation_breadcrumb'] = [
            *build_navigation_breadcrumb('platform_operations.infrastructure_automation.index'),
            BreadcrumbItem('Remote Preflight Checker').as_dict(),
        ]
    if access_reference_host is not None and (
        details is None or details['connection'].id != connection_id or not details.get('pilot_access')
    ):
        return redirect(
            url_for('platform_operations.infrastructure_automation.index', tab='plans', connection_id=connection_id),
            code=303,
        )
    if credential_evidence_open:
        if (
            details is None
            or details['connection'].id != connection_id
            or not details.get('pilot_access')
            or not is_source_only_inventory_preparation(details['connection'])
        ):
            abort(404)
        # A missing controller marker still renders the safe unavailable state
        # in the authorized modal, without enabling any request action.
        details['managed_ssh_evidence_available'] = True
    runtime_review_open = runtime_review == '1'
    if runtime_review_open and (
        details is None or details['connection'].id != connection_id or not details.get('runtime_preparation_available')
    ):
        abort(404)
    return render_template(
        template,
        active_tab=tab,
        access_reference_host=access_reference_host,
        access_reference_ref=access_reference_ref,
        credential_evidence_open=credential_evidence_open,
        runtime_review_open=runtime_review_open,
        runtime_review_ref=runtime_review_ref,
        technical_review_open=technical_review_open,
        technical_review_ref=technical_review_ref,
        selecting_scope=selecting_scope,
        review_event=review_event,
        inventory_check_fallback=inventory_check_fallback,
        ssh_import_event=ssh_import_event,
        ssh_import_ref=ssh_import_ref,
        **context,
    )


@bp.route('/issuer-preparation', methods=['GET', 'POST'])
@permission_required('integrations.manage')
@permission_required('secrets_pki.view')
def issuer_setup() -> ResponseReturnValue:
    """Kubespray-owned entry point; credential authority remains provider-owned."""
    return issuer_preparation_response()


@bp.get('/issuer-receipt-status')
@permission_required('integrations.manage')
@permission_required('secrets_pki.view')
def issuer_receipt_status() -> ResponseReturnValue:
    """Recheck the configured issuer receipt without navigating out of Kubespray."""
    return issuer_receipt_status_response()


@bp.get('/connections/<int:connection_id>/issuer-receipt-status')
@permission_required('integrations.manage')
def issuer_setup_scoped_receipt_status(connection_id: int) -> ResponseReturnValue:
    """Recheck for an eligible local participant, not only an export administrator."""
    if request.args:
        abort(400)
    scope = local_issuer_setup_review_scope()
    if scope is None:
        abort(404)
    connection = db.session.get(IntegrationInstance, connection_id)
    posture = setup_review_posture(connection, scope, current_user)
    if posture is None:
        abort(404)
    return render_issuer_receipt_status(posture['receipt_verified'])
