"""Dedicated automation-queue localhost facts and review jobs; no remote execution or mutation."""

from __future__ import annotations

from importlib import import_module
from tempfile import TemporaryDirectory
from typing import Any

from celery import shared_task

from app.extensions.db import db
from app.infrastructure_automation.kubernetes.committed_preflight import committed_kubespray_preflight
from app.infrastructure_automation.kubernetes.plan_review import (
    PLAN_OPERATION,
    PLAN_RESULT_TYPE,
    KubesprayPlanReview,
    build_kubespray_plan_review,
)
from app.infrastructure_automation.remote_job_review import run_remote_preflight_review
from app.infrastructure_automation.source import (
    INVENTORY,
    OPERATION_ID,
    SOURCE_REPOSITORY,
    AutomationPilotDenied,
    normalize_facts,
    verify_localhost_source,
    verify_read_only_runner_stats,
)
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution
from app.platform_operations.jobs.execution import (
    JobCancellationRequested,
    JobExecutionContext,
    JobExecutionUnavailable,
)
from app.platform_operations.jobs.fingerprint import payload_fingerprint

AUTOMATION_QUEUE = 'automation'


@shared_task(
    name='app.infrastructure_automation.tasks.collect_localhost_facts',
    bind=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def collect_localhost_facts(self: Any, *, source_path: str, source_sha: str, job_execution_id: int) -> dict[str, str]:
    context = JobExecutionContext(task_id=str(self.request.id), job_execution_id=job_execution_id)
    try:
        root = verify_localhost_source(source_path, source_sha)
        context.start(message='Collecting read-only Linux facts from local automation worker', stage='preflight')
        context.checkpoint(message='Approved exact source and local-only inventory verified', stage='execution')
        try:
            ansible_runner = import_module('ansible_runner')
        except ImportError as exc:
            raise AutomationPilotDenied('Pinned Ansible Runner dependency is unavailable') from exc
        # Runner event artifacts are transient, not committed KAORI evidence.
        with TemporaryDirectory(prefix='kaori-automation-localhost-') as private_data_dir:
            runner = ansible_runner.run(
                private_data_dir=private_data_dir,
                project_dir=str(root / 'ansible/playbooks'),
                playbook='linux_host_facts.yml',
                inventory=str(root / INVENTORY),
                limit='localhost',
                quiet=True,
                timeout=120,
                suppress_env_files=True,
                envvars={
                    'ANSIBLE_CONFIG': str(root / 'ansible/ansible.cfg'),
                    'ANSIBLE_HOST_KEY_CHECKING': 'True',
                },
            )
            if runner.status != 'successful' or runner.rc != 0:
                raise AutomationPilotDenied('Runner did not complete the read-only operation')
            verify_read_only_runner_stats(runner.stats)
            facts = normalize_facts(list(runner.events))
        context.succeed(
            result_type='automation_read_only_host_facts',
            result_summary={
                'repository': SOURCE_REPOSITORY,
                'source_sha': source_sha,
                'operation_id': OPERATION_ID,
                'target': 'automation-worker:localhost',
                'environment_attestation': 'NOT VERIFIED',
                'changed': False,
                'readback': 'ansible-setup-facts',
                'facts': facts,
            },
        )
        return {'status': 'succeeded', 'operation_id': OPERATION_ID}
    except JobExecutionUnavailable:
        return {'status': 'blocked', 'operation_id': OPERATION_ID}
    except Exception:
        # Never expose original Runner exceptions, paths, secrets or raw events.
        context.fail(
            'Read-only Ansible pilot failed. Inspect sanitized canonical JobExecution evidence.',
            error_code='automation_pilot_failed',
        )
        return {'status': 'failed', 'operation_id': OPERATION_ID}


@shared_task(
    name='app.infrastructure_automation.tasks.materialize_kubespray_plan_review',
    bind=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def materialize_kubespray_plan_review(
    self: Any,
    *,
    connection_id: int,
    host_preflight_job_id: int,
    job_execution_id: int,
) -> dict[str, str]:
    """Commit one read-only candidate through the canonical automation job.

    No SSH/Runner/Kubernetes API is reachable through this operation. The
    preflight source is checked again on-worker immediately before commit.
    """
    context = JobExecutionContext(task_id=str(self.request.id), job_execution_id=job_execution_id)
    try:
        if (
            type(connection_id) is not int
            or type(host_preflight_job_id) is not int
            or type(job_execution_id) is not int
        ):
            return {'status': 'blocked'}
        request_job = db.session.get(JobExecution, job_execution_id)
        if not _matches_plan_job(request_job, connection_id, str(self.request.id)):
            return {'status': 'blocked'}
        context.start(message='Qualifying reviewed Kubespray Plan evidence', stage='preflight')
        connection = db.session.get(IntegrationInstance, connection_id)
        host_job = db.session.get(JobExecution, host_preflight_job_id)
        if connection is None or host_job is None:
            raise ValueError('Preflight identity unavailable')
        if (
            connection.integration_type != 'configuration_automation'
            or connection.provider_key != 'ansible'
            or not connection.enabled
            or connection.lifecycle_status != 'active'
            or host_job.integration_instance_id != connection_id
        ):
            raise ValueError('Unqualified source connection')
        if request_job is None:
            raise ValueError('Canonical Plan request is missing')
        plan = _qualify_dispatched_plan(connection, host_job, request_job)

        context.checkpoint(message='Checking latest evidence and Plan fingerprint', stage='verification')
        db.session.refresh(connection)
        db.session.refresh(host_job)
        db.session.refresh(request_job)
        if not _matches_plan_job(request_job, connection_id, str(self.request.id)):
            raise ValueError('Plan request changed before evidence commit')
        rechecked = _qualify_dispatched_plan(connection, host_job, request_job)
        if rechecked.plan_fingerprint != plan.plan_fingerprint:
            raise ValueError('Plan preflight changed before evidence commit')
        fingerprint = rechecked.plan_fingerprint
        if fingerprint is None:
            raise ValueError('Verified plan fingerprint is missing')
        context.succeed(result_type=PLAN_RESULT_TYPE, result_summary=rechecked.committed_summary())
        return {'status': 'succeeded', 'plan_fingerprint': fingerprint}
    except JobCancellationRequested:
        context.canceled(message='Kubespray Plan review canceled before evidence commit.')
        return {'status': 'canceled'}
    except JobExecutionUnavailable:
        return {'status': 'blocked'}
    except Exception:
        # Never put inventory contents, Python traceback, secrets or raw input
        # into canonical job errors or Celery result.
        context.fail(
            'Kubespray Plan review blocked. Revalidate host/source evidence before retrying.',
            error_code='kubespray_plan_review_unqualified',
        )
        return {'status': 'blocked'}


def _matches_plan_job(job: JobExecution | None, connection_id: int, task_id: str) -> bool:
    return (
        job is not None
        and job.celery_task_id == task_id
        and job.integration_instance_id == connection_id
        and job.integration_type == 'configuration_automation'
        and job.job_type == 'infrastructure_automation'
        and job.operation == PLAN_OPERATION
        and job.queue_name == AUTOMATION_QUEUE
        and job.scope_type == 'ansible_source_connection'
        and job.scope_key == str(connection_id)
    )


def _qualify_dispatched_plan(
    connection: IntegrationInstance, host_job: JobExecution, request_job: JobExecution
) -> KubesprayPlanReview:
    """Use exactly the same qualification before and after the worker checkpoint."""
    latest = committed_kubespray_preflight(connection)
    if latest.state != 'ready_for_review' or latest.facts_job_public_id != host_job.public_id:
        raise ValueError('Preflight was superseded or is not qualified')
    plan = build_kubespray_plan_review(connection, host_job)
    if (
        plan.status != 'requires_independent_approval'
        or not plan.plan_fingerprint
        or plan.host_registry_fingerprint != latest.host_registry_fingerprint
        or plan.host_access_fingerprint != latest.host_access_fingerprint
        or not latest.inventory_store_binding
        or plan.inventory_store_binding != latest.inventory_store_binding
        or request_job.parameter_fingerprint != payload_fingerprint(plan.dispatch_parameters())
    ):
        raise ValueError('Review-only Plan differs from the committed dispatch request')
    return plan


@shared_task(
    name='app.infrastructure_automation.tasks.materialize_remote_preflight_review',
    bind=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def materialize_remote_preflight_review(self: Any, *, connection_id: int, job_execution_id: int) -> dict[str, str]:
    """Review-only job; no material access, Runner or SSH transport."""
    task_id = self.request.id
    worker = self.request.hostname
    if not isinstance(task_id, str) or not isinstance(worker, str):
        return {'status': 'blocked'}
    return run_remote_preflight_review(
        job_id=job_execution_id, task_id=task_id, connection_id=connection_id, worker_identity=worker
    )


@shared_task(
    name='app.infrastructure_automation.tasks.verify_committed_kubespray_inventory_parser',
    bind=True,
    acks_late=True,
    reject_on_worker_lost=True,
)
def verify_committed_kubespray_inventory_parser(
    self: Any, *, connection_id: int, fingerprint: str, job_execution_id: int
) -> dict[str, str]:
    """Parse the historical readback without any SSH, Runner, or provider request."""
    from app.infrastructure_automation.kubernetes.inventory_parser_job import (
        PARSER_OPERATION,
        commit_inventory_parser_review,
        parser_parameters,
        parser_review_enabled,
        qualifies_parser_job,
    )

    task_id = str(self.request.id or '')
    if not parser_review_enabled() or type(job_execution_id) is not int or job_execution_id < 1:
        return {'status': 'blocked'}
    try:
        params = parser_parameters(fingerprint)
        row = db.session.get(JobExecution, job_execution_id)
        if not qualifies_parser_job(row, connection_id, fingerprint, task_id):
            return {'status': 'blocked'}
    except ValueError:
        return {'status': 'blocked'}
    finally:
        db.session.rollback()
    context = JobExecutionContext(task_id=task_id, job_execution_id=job_execution_id)
    try:
        context.start(message='Checking the exact stored inventory with the offline Ansible parser', stage='validation')
        context.checkpoint(message='Checking current snapshot and requester access', stage='validation')
        commit_inventory_parser_review(
            job_execution_id=job_execution_id, task_id=task_id, connection_id=connection_id, fingerprint=fingerprint
        )
        context.succeed(result_summary=params, result_type=PARSER_OPERATION)
        return {'status': 'succeeded'}
    except JobExecutionUnavailable:
        return {'status': 'blocked'}
    except JobCancellationRequested:
        context.canceled(message='Offline inventory parser review canceled before evidence commit.')
        return {'status': 'canceled'}
    except Exception:
        db.session.rollback()
        context.fail('Offline inventory parser review did not qualify.', error_code='inventory_parser_unqualified')
        return {'status': 'failed'}
