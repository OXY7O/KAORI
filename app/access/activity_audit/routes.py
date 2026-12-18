from __future__ import annotations

from typing import Any

from flask import Blueprint, Response, abort, make_response, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue
from flask_login import current_user

from app.access.activity_audit.administrative_sources import (
    build_administrative_evidence_context,
    resolve_administrative_scope,
)
from app.access.activity_audit.service import (
    build_activity_audit_context,
    get_activity_audit_detail,
    get_activity_audit_summary,
)
from app.access.activity_audit.source_links import build_related_source_links
from app.access.rbac.decorators import permission_required

bp = Blueprint('activity_audit', __name__)


@bp.after_request
def _prevent_evidence_caching(response: Response) -> Response:
    response.headers['Cache-Control'] = 'no-store, max-age=0'
    response.vary.update(('HX-Request', 'HX-Target', 'HX-History-Restore-Request'))
    return response


def _request_int(name: str, default: int) -> int:
    raw_value = request.args.get(name, str(default))
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return default


def _is_htmx_request() -> bool:
    return request.headers.get('HX-Request') == 'true' and request.headers.get('HX-History-Restore-Request') != 'true'


def _can_review_kubespray_audit() -> bool:
    return all(current_user.has_permission(key) for key in ('integrations.manage', 'inventory.view', 'jobs.execute'))


def _administrative_context() -> dict[str, Any]:
    evidence = build_administrative_evidence_context(
        scope=request.args.get('admin_scope'),
        page=_request_int('admin_page', 1),
        per_page=_request_int('admin_per_page', 5),
        search=request.args.get('admin_search', ''),
        outcome=request.args.get('admin_outcome', 'all'),
        time_range=request.args.get('admin_time_range', 'all'),
        can_view_jobs=current_user.has_permission('jobs.view'),
        can_manage_tenants=current_user.has_permission('tenant.manage'),
        can_review_kubespray=_can_review_kubespray_audit(),
        can_browse_job_archives=current_user.has_permission('platform_operations.view_data_lifecycle'),
    )
    if evidence is None:
        abort(403)
    return evidence


@bp.get('/')
@permission_required('activity_audit.view')
def index() -> ResponseReturnValue:
    is_htmx = _is_htmx_request()
    target = request.headers.get('HX-Target') if is_htmx else None
    has_administrative_sources = (
        current_user.has_permission('jobs.view')
        or current_user.has_permission('tenant.manage')
        or _can_review_kubespray_audit()
    )
    requested_view = request.args.get('view')
    # Retain published admin_scope/admin_page URLs until consumer retirement is qualified.
    admin_view_requested = requested_view == 'administrative' or (
        requested_view is None and ('admin_scope' in request.args or 'admin_page' in request.args)
    )
    selected_audit_tab = 'administrative' if admin_view_requested else 'activity'
    context: dict[str, Any] = {
        'selected_audit_tab': selected_audit_tab,
        'has_administrative_sources': has_administrative_sources,
    }
    if admin_view_requested:
        if not has_administrative_sources:
            abort(403)
        context['administrative_evidence'] = _administrative_context()
        if is_htmx:
            if target == 'activity-administrative-evidence':
                return render_template(
                    'access/activity_audit/partials/_administrative_evidence.html',
                    administrative_evidence=context['administrative_evidence'],
                    embedded=True,
                )
            if target == 'activity-audit-records':
                return render_template('access/activity_audit/partials/_audit_records_workspace.html', **context)
        # Overview is always Notification-backed, but the inactive register is not queried.
        context['summary'] = get_activity_audit_summary()
        return render_template('access/activity_audit/index.html', **context)

    context.update(
        build_activity_audit_context(
            actor_key=request.args.get('actor_key'),
            page=_request_int('page', 1),
            per_page=_request_int('per_page', 5),
            status=request.args.get('status', 'all'),
            category=request.args.get('category', 'all'),
            time_range=request.args.get('time_range', '7d'),
            search=request.args.get('search', ''),
            include_summary=not is_htmx,
        )
    )
    if is_htmx:
        if target == 'activity-audit-records':
            return render_template('access/activity_audit/partials/_audit_records_workspace.html', **context)
        return render_template('access/activity_audit/partials/_activity_table_card.html', embedded=True, **context)
    return render_template('access/activity_audit/index.html', **context)


@bp.get('/<int:notification_id>/details')
@permission_required('activity_audit.view')
def detail(notification_id: int) -> ResponseReturnValue:
    item = get_activity_audit_detail(notification_id=notification_id)
    if item is None:
        return ('Activity not found.', 404)
    item['related_sources'] = build_related_source_links(
        notification_id=notification_id,
        can_view_jobs=current_user.has_permission('jobs.view'),
        can_view_deliveries=current_user.has_permission('integrations.manage'),
        can_view_tenants=(current_user.has_permission('tenant.view') or current_user.has_permission('tenant.manage')),
    )
    return render_template('access/activity_audit/partials/_activity_detail.html', item=item)


@bp.get('/administrative-evidence')
@permission_required('activity_audit.view')
def administrative_evidence() -> ResponseReturnValue:
    """Separate permissioned administrative register; never mix Notification rows."""
    if not _is_htmx_request():
        resolved = resolve_administrative_scope(
            request.args.get('admin_scope'),
            can_view_jobs=current_user.has_permission('jobs.view'),
            can_manage_tenants=current_user.has_permission('tenant.manage'),
            can_review_kubespray=_can_review_kubespray_audit(),
        )
        if resolved is None:
            abort(403)
        scope, _ = resolved
        # The destination normalizes these filters and loads the register once.
        return redirect(
            url_for(
                'access.activity_audit.index',
                view='administrative',
                admin_scope=scope,
                admin_page=_request_int('admin_page', 1),
                admin_per_page=_request_int('admin_per_page', 5),
                admin_search=request.args.get('admin_search', '').strip()[:120],
                admin_outcome=request.args.get('admin_outcome', 'all'),
                admin_time_range=request.args.get('admin_time_range', 'all'),
            )
        )
    evidence = _administrative_context()
    response = make_response(
        render_template(
            'access/activity_audit/partials/_administrative_evidence.html',
            administrative_evidence=evidence,
        )
    )
    return response
