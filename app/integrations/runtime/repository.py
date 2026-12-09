from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import cast

from celery.app.task import Task
from celery.exceptions import CeleryError
from flask import current_app
from kombu.exceptions import OperationalError as KombuOperationalError

from app.common.pagination import PER_PAGE_OPTIONS, build_pagination_window
from app.extensions.db import db
from app.integrations.contracts import RuntimeState
from app.integrations.runtime.notifications import is_health_degradation
from app.models.runtime import IntegrationRuntimeObservation


def persist_runtime_state(
    state: RuntimeState,
    *,
    trigger_type: str,
    integration_instance_id: int | None = None,
    operation: str | None = None,
    job_execution_id: int | None = None,
) -> IntegrationRuntimeObservation:
    prior = (
        IntegrationRuntimeObservation.query.filter_by(integration_instance_id=integration_instance_id)
        .order_by(IntegrationRuntimeObservation.id.desc())
        .first()
        if integration_instance_id is not None
        else None
    )
    row = IntegrationRuntimeObservation()
    row.integration_instance_id = integration_instance_id
    row.integration_type = state.integration_type
    row.provider_key = state.provider_key
    row.adapter_key = state.adapter_key
    row.instance_id = state.instance_id
    row.instance_name = state.instance_name
    row.trigger_type = trigger_type
    row.readiness = state.readiness
    row.health_status = state.health.status
    row.health_score = state.health.score
    row.latency_ms = state.latency_ms
    row.compatibility_profile = state.snapshot.compatibility_profile
    row.capability_profile = state.snapshot.profile
    row.capability_snapshot = {
        'capabilities': list(state.snapshot.capabilities),
        'metadata': state.snapshot.metadata,
    }
    # Operation provenance is deliberately opt-in for the GitHub observation contract.
    # Existing immutable snapshots remain unchanged and unclassified.
    if (
        state.integration_type == 'source_control'
        and state.provider_key == 'github'
        and operation in {'full_validation', 'runtime_refresh'}
    ):
        row.capability_snapshot = {
            **row.capability_snapshot,
            'operation': operation,
            'job_execution_id': job_execution_id,
        }
    row.diagnostics = [
        {
            'key': diagnostic.key,
            'label': diagnostic.label,
            'category': diagnostic.category,
            'status': diagnostic.status,
            'detail': diagnostic.detail,
            'duration_ms': diagnostic.duration_ms,
            'severity': diagnostic.severity,
            'recommendation': diagnostic.recommendation,
        }
        for diagnostic in state.diagnostics
    ]
    row.message = state.message
    row.observed_at = state.observed_at
    db.session.add(row)
    db.session.flush()
    db.session.commit()
    if integration_instance_id is not None and is_health_degradation(prior, row):
        # Provider observation is already durable; a delivery outage must not roll it back.
        try:
            from app.integrations.runtime.notification_delivery_task import dispatch_integration_health_notification

            cast(Task, dispatch_integration_health_notification).apply_async(
                args=[row.id],
                queue=str(current_app.config.get('INTEGRATION_RUNTIME_CELERY_QUEUE') or 'integration-runtime'),
            )
        except (CeleryError, KombuOperationalError, OSError, RuntimeError):
            logging.getLogger(__name__).warning(
                'Integration health notification enqueue unavailable for observation %s.', row.id
            )
    return row


def list_runtime_history(
    integration_type: str,
    instance_id: str,
    *,
    limit: int = 5,
) -> list[IntegrationRuntimeObservation]:
    return (
        IntegrationRuntimeObservation.query.filter_by(
            integration_type=integration_type,
            instance_id=str(instance_id),
        )
        .order_by(
            IntegrationRuntimeObservation.observed_at.desc(),
            IntegrationRuntimeObservation.id.desc(),
        )
        .limit(limit)
        .all()
    )


def runtime_history_query(
    integration_type: str,
    instance_id: str,
    *,
    integration_instance_id: int | None = None,
    provider_key: str | None = None,
    adapter_key: str | None = None,
):
    """Scope committed history; optional canonical and implementation identity narrow it."""
    query = IntegrationRuntimeObservation.query.filter_by(
        integration_type=integration_type,
        instance_id=str(instance_id),
    )
    if integration_instance_id is not None:
        query = query.filter_by(integration_instance_id=integration_instance_id)
    if provider_key is not None:
        query = query.filter_by(provider_key=provider_key)
    if adapter_key is not None:
        query = query.filter_by(adapter_key=adapter_key)
    return query


@dataclass(frozen=True, slots=True)
class RuntimeHistoryFilters:
    trigger_type: str = ''
    health_status: str = ''
    readiness: str = ''


def paginate_runtime_history(
    integration_type: str,
    instance_id: str,
    *,
    page: int = 1,
    per_page: int = 5,
    filters: RuntimeHistoryFilters | None = None,
    integration_instance_id: int | None = None,
    provider_key: str | None = None,
    adapter_key: str | None = None,
) -> tuple[list[IntegrationRuntimeObservation], dict[str, object]]:
    filters = filters or RuntimeHistoryFilters()
    trigger_filter = _normalized_filter(filters.trigger_type, {'manual', 'scheduled', 'recovery'})
    health_filter = _normalized_filter(filters.health_status, {'healthy', 'degraded', 'unhealthy'})
    readiness_filter = _normalized_filter(
        filters.readiness,
        {'ready', 'degraded', 'validation_required', 'blocked'},
    )

    query = runtime_history_query(
        integration_type,
        instance_id,
        integration_instance_id=integration_instance_id,
        provider_key=provider_key,
        adapter_key=adapter_key,
    )
    if trigger_filter:
        query = query.filter(IntegrationRuntimeObservation.trigger_type == trigger_filter)
    if health_filter:
        query = query.filter(IntegrationRuntimeObservation.health_status == health_filter)
    if readiness_filter:
        query = query.filter(IntegrationRuntimeObservation.readiness == readiness_filter)

    window = build_pagination_window(
        total_items=query.count(),
        page=page,
        per_page=per_page,
        allowed_per_page=PER_PAGE_OPTIONS,
    )
    rows = (
        query.order_by(
            IntegrationRuntimeObservation.observed_at.desc(),
            IntegrationRuntimeObservation.id.desc(),
        )
        .offset(window.offset)
        .limit(window.per_page)
        .all()
    )
    return rows, {
        **window.as_dict(),
        'allowed_per_page': PER_PAGE_OPTIONS,
        'filters': {
            'trigger_type': trigger_filter,
            'health_status': health_filter,
            'readiness': readiness_filter,
        },
    }


def _normalized_filter(value: object, allowed: set[str]) -> str:
    normalized = str(value or '').strip().lower()
    return normalized if normalized in allowed else ''
