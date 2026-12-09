from __future__ import annotations

from typing import Any

from flask import url_for
from flask.typing import ResponseReturnValue
from sqlalchemy.exc import SQLAlchemyError

from app.intelligence.alert_intelligence.application import apply_case_mutation
from app.intelligence.alert_intelligence.route_utils import (
    active_records_htmx_request as _active_records_htmx_request,
)
from app.intelligence.alert_intelligence.route_utils import (
    active_records_response as _active_records_response,
)
from app.intelligence.alert_intelligence.route_utils import (
    actor_user_id as _actor_user_id,
)
from app.intelligence.alert_intelligence.route_utils import (
    modal_case_htmx_request as _modal_case_htmx_request,
)
from app.intelligence.alert_intelligence.route_utils import (
    modal_case_response as _modal_case_response,
)
from app.intelligence.alert_intelligence.route_utils import (
    redirect_to_workspace as _redirect,
)
from app.platform_operations.notifications.service import record_operational_activity


def _case_mutation(
    public_id: str,
    *,
    event_type: str,
    success_title: str,
    success_message: str,
    operation,
    tab: str = 'active',
    after_commit=None,
) -> ResponseReturnValue:
    try:
        case = apply_case_mutation(public_id, operation=operation)
    except (ValueError, SQLAlchemyError) as exc:
        _queue_intelligence_activity(
            event_type=f'{event_type}_failed',
            status='error',
            title='Alert operation not applied',
            message=str(exc),
            delivery_policy='deck_on_failure',
            metadata={'case_id': public_id},
        )
        if _modal_case_htmx_request():
            return _modal_case_response(case_id=public_id)
        if _active_records_htmx_request():
            return _active_records_response(case_id=public_id)
        return _redirect(tab='active', case_id=public_id)
    if case is None:
        _queue_intelligence_activity(
            event_type=f'{event_type}_unavailable',
            status='warning',
            title='Alert case unavailable',
            message='The selected alert case no longer exists.',
            delivery_policy='deck_on_failure',
            metadata={'case_id': public_id},
        )
        if _modal_case_htmx_request():
            return ('Alert case unavailable.', 404)
        if _active_records_htmx_request():
            return _active_records_response()
        return _redirect(tab=tab)

    action_url = url_for(
        'alert_intelligence.index',
        tab=tab,
        domain=case.domain,
        asset=case.asset_key or 'all',
        case=case.public_id,
    )
    _queue_intelligence_activity(
        event_type=event_type,
        status='success',
        title=success_title,
        message=success_message,
        action_url=action_url,
        metadata={'case_id': case.public_id, 'domain': case.domain, 'asset_key': case.asset_key},
    )
    if after_commit is not None:
        after_commit(case)

    if _modal_case_htmx_request():
        return _modal_case_response(case_id=case.public_id, tab=tab)
    if _active_records_htmx_request():
        return _active_records_response(case_id=case.public_id)
    return _redirect(tab=tab, case_id=case.public_id)


def _queue_intelligence_activity(
    *,
    event_type: str,
    status: str,
    title: str,
    message: str,
    detail: str | None = None,
    action_url: str | None = None,
    metadata: dict[str, Any] | None = None,
    delivery_policy: str = 'audit_only',
) -> None:
    record_operational_activity(
        user_id=_actor_user_id(),
        event_type=event_type,
        status=status,
        title=title,
        message=message,
        detail=detail,
        action_url=action_url,
        metadata={'module': 'Intelligence', **(metadata or {})},
        queue_feedback=True,
        delivery_policy=delivery_policy,
    )


def _notify_alert_case_assignment(case, owner_user_id: int | None) -> None:
    if owner_user_id is None:
        return
    record_operational_activity(
        user_id=owner_user_id,
        event_type='alert_case_assigned',
        status='info',
        title='Alert Case Assigned',
        message=f'{case.alert_name} was assigned to you for operational follow-up.',
        detail='Review evidence, acknowledge ownership, track remediation, and close the case only after verification.',
        action_url=url_for(
            'alert_intelligence.index',
            tab='active',
            domain=case.domain,
            asset=case.asset_key or 'all',
            case=case.public_id,
        ),
        metadata={
            'module': 'Intelligence',
            'case_id': case.public_id,
            'domain': case.domain,
            'asset_key': case.asset_key,
            'work_inbox': True,
        },
        queue_feedback=False,
        delivery_policy='persistent',
    )
