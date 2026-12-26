"""Canonical offline Ansible parser job for a committed local OpenBao readback."""

from __future__ import annotations

import os
import re
from typing import Any

from sqlalchemy import text

from app.access.scope_policy import lock_explicit_permissions
from app.common.local_provider_policy import local_provider_enabled
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
from app.infrastructure_automation.kubernetes.inventory_receipt import (
    _provider_origin,
    committed_inventory_receipt_review,
    verify_parser_for_readback,
)
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent, _source
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution
from app.platform_operations.jobs.dispatcher import JobDispatchOptions, enqueue_canonical_job
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.platform_operations.notifications.service import stage_operational_activity

PARSER_OPERATION = 'kubespray_inventory_parser_review'
PARSER_PERMISSIONS = {'integrations.manage', 'inventory.view', 'jobs.execute'}
_QUEUE = 'automation'


def parser_review_enabled() -> bool:
    return local_provider_enabled() and os.getenv('KAORI_LOCAL_INVENTORY_PARSER_REVIEW') == '1'


def parser_parameters(fingerprint: str) -> dict[str, Any]:
    if type(fingerprint) is not str or re.fullmatch(r'[0-9a-f]{64}', fingerprint) is None:
        raise ValueError('A canonical inventory fingerprint is required.')
    return {'fingerprint': fingerprint, 'execution_authorized': False}


def qualifies_parser_job(job: JobExecution | None, connection_id: int, fingerprint: str, task_id: str) -> bool:
    return (
        type(connection_id) is int
        and connection_id > 0
        and bool(task_id)
        and job is not None
        and type(job.requested_by_user_id) is int
        and job.requested_by_user_id > 0
        and job.celery_task_id == task_id
        and job.integration_instance_id == connection_id
        and job.integration_type == 'configuration_automation'
        and job.job_type == 'infrastructure_automation'
        and job.operation == PARSER_OPERATION
        and job.queue_name == _QUEUE
        and job.scope_type == 'ansible_source_connection'
        and job.scope_key == str(connection_id)
        and job.parameter_fingerprint == payload_fingerprint(parser_parameters(fingerprint))
    )


def dispatch_inventory_parser_review(
    connection: IntegrationInstance, *, fingerprint: str, actor_id: int
) -> tuple[JobExecution, bool]:
    from app.infrastructure_automation.tasks import verify_committed_kubespray_inventory_parser

    parameters = parser_parameters(fingerprint)
    if (
        not parser_review_enabled()
        or not is_source_only_inventory_preparation(connection)
        or type(actor_id) is not int
        or actor_id < 1
    ):
        raise ValueError('Local inventory parser review is unavailable.')
    review = committed_inventory_receipt_review(connection)
    if review.state != 'parser_unchecked' or review.fingerprint != fingerprint or review.provider_label != 'OpenBao':
        raise ValueError('The OpenBao receipt is missing or changed.')
    return enqueue_canonical_job(
        task=verify_committed_kubespray_inventory_parser,
        task_kwargs={'connection_id': connection.id, 'fingerprint': fingerprint},
        job_type='infrastructure_automation',
        operation=PARSER_OPERATION,
        queue_name=_QUEUE,
        workload_class='validation',
        requested_by_user_id=actor_id,
        resource_group=f'kubespray:inventory-parser:{connection.id}',
        scope_type='ansible_source_connection',
        scope_key=str(connection.id),
        integration_type='configuration_automation',
        integration_instance_id=connection.id,
        parameters=parameters,
        max_attempts=1,
        dispatch_options=JobDispatchOptions(
            require_registered_worker=True, soft_time_limit_seconds=25, hard_time_limit_seconds=35
        ),
    )


def commit_inventory_parser_review(
    *, job_execution_id: int, task_id: str, connection_id: int, fingerprint: str
) -> None:
    """Update the historical receipt only after this worker parsed the exact snapshot."""
    if not parser_review_enabled() or db.engine.dialect.name != 'postgresql':
        raise ValueError('Local inventory parser review is unavailable.')
    try:
        db.session.execute(text("SET LOCAL lock_timeout = '4s'"))
        db.session.execute(text("SET LOCAL statement_timeout = '8s'"))
        # Match publication's connection-first lock order before policy and actor rows.
        connection = db.session.get(IntegrationInstance, connection_id, with_for_update=True, populate_existing=True)
        if connection is None or not is_source_only_inventory_preparation(connection):
            raise ValueError('Local inventory source changed.')
        job = db.session.get(JobExecution, job_execution_id, with_for_update=True, populate_existing=True)
        if job is None or job.status != 'running' or not qualifies_parser_job(job, connection_id, fingerprint, task_id):
            raise ValueError('Canonical parser job changed or was canceled.')
        actor_id = job.requested_by_user_id
        if type(actor_id) is not int or actor_id <= 0 or not lock_explicit_permissions(actor_id, PARSER_PERMISSIONS):
            raise ValueError('Current inventory parser permission is required.')
        review = committed_inventory_receipt_review(connection)
        if (
            review.state not in {'parser_unchecked', 'historical_aligned'}
            or review.fingerprint != fingerprint
            or review.provider_label != 'OpenBao'
        ):
            raise ValueError('Current recorded inventory differs from the parser request.')
        if review.parser_verified:
            return
        metadata = connection.metadata_json
        if not isinstance(metadata, dict) or not isinstance(metadata.get('local_inventory_store_receipt'), dict):
            raise ValueError('Current recorded inventory differs from the parser request.')
        receipt = metadata['local_inventory_store_receipt']
        provider_id = receipt['provider_id']
        provider = db.session.get(IntegrationInstance, provider_id, with_for_update=True, populate_existing=True)
        endpoint = _provider_origin(provider, receipt) if provider is not None else None
        if endpoint is None:
            raise ValueError('Current provider origin is unavailable.')
        intent = LocalInventoryStoreIntent(
            connection_id,
            provider_id,
            receipt['cluster_id'],
            receipt['mount'],
            receipt['pod_cidr'],
            receipt['service_cidr'],
        )
        _, inventory = _source(intent)
        verified = verify_parser_for_readback(
            receipt,
            expected_fingerprint=fingerprint,
            connection_id=connection_id,
            inventory=inventory,
            provider_id=provider_id,
            provider_key='openbao',
            endpoint=endpoint,
        )
        connection.metadata_json = {**metadata, 'local_inventory_store_receipt': verified}
        stage_operational_activity(
            user_id=job.requested_by_user_id,
            event_type='automation_local_inventory_parser_verified',
            status='success',
            title='Ansible inventory parser verified',
            message='The recorded OpenBao inventory matched the offline parser. No cluster execution was authorized.',
            metadata={'integration_instance_id': connection_id, **parser_parameters(fingerprint)},
            delivery_policy='audit_only',
        )
        db.session.commit()
    finally:
        db.session.rollback()
