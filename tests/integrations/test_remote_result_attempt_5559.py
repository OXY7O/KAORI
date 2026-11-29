"""Candidate result attempt guard; actual PostgreSQL lock test is opt-in CI only."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.infrastructure_automation import remote_result_attempt as service
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint

_NOW = datetime(2026, 11, 29, tzinfo=UTC)
_ATTEMPT = service.RemoteResultAttempt(7, 31, *('a' * 64,) * 5)


def _fields(now):
    parameters = _ATTEMPT.parameters()
    return {
        'public_id': str(uuid4()),
        'job_type': 'infrastructure_automation',
        'operation': service.RESULT_OPERATION,
        'queue_name': 'automation',
        'workload_class': 'validation',
        'requested_by_user_id': _ATTEMPT.actor_id,
        'integration_instance_id': _ATTEMPT.connection_id,
        'integration_type': 'configuration_automation',
        'scope_type': 'ansible_source_connection',
        'scope_key': str(_ATTEMPT.connection_id),
        'resource_group': f'kubespray:remote-preflight-facts:{_ATTEMPT.connection_id}',
        'status': 'running',
        'max_attempts': 1,
        'attempt_count': 1,
        'cancel_requested_at': None,
        'completed_at': None,
        'result_summary_json': None,
        'result_reference': None,
        'result_type': None,
        'deduplication_key': str(uuid4()),
        'active_deduplication_key': str(uuid4()),
        'queued_at': now - timedelta(seconds=2),
        'started_at': now - timedelta(seconds=1),
        'expires_at': now + timedelta(seconds=30),
        'celery_task_id': str(uuid4()),
        'payload_json': parameters,
        'parameter_fingerprint': payload_fingerprint(parameters),
    }


def test_exact_attempt_binding_ignores_only_progress():
    job = SimpleNamespace(**_fields(_NOW))
    job.payload_json['_progress'] = {'percent': 10}
    binding = service._match_attempt(job, task_id=job.celery_task_id, attempt=_ATTEMPT, now=_NOW)
    assert binding == _ATTEMPT.binding(job.public_id)


@pytest.mark.parametrize(
    'change',
    [
        {'operation': 'automation_remote_preflight_review'},
        {'operation': 'automation_kubespray_apply'},
        {'status': 'succeeded'},
        {'status': 'queued'},
        {'attempt_count': 2},
        {'max_attempts': 2},
        {'cancel_requested_at': _NOW},
        {'completed_at': _NOW},
        {'result_summary_json': {}},
        {'result_type': 'other'},
        {'expires_at': _NOW},
        {'started_at': None},
        {'parameter_fingerprint': 'b' * 64},
        {'requested_by_user_id': 8},
        {'active_deduplication_key': None},
        {'payload_json': {**_ATTEMPT.parameters(), 'attempt_nonce': 'b' * 64}},
    ],
)
def test_wrong_or_consumed_attempt_denied(change):
    job = SimpleNamespace(**{**_fields(_NOW), **change})
    with pytest.raises(AutomationPilotDenied):
        service._match_attempt(job, task_id=job.celery_task_id, attempt=_ATTEMPT, now=_NOW)


def test_wrong_task_denied():
    job = SimpleNamespace(**_fields(_NOW))
    with pytest.raises(AutomationPilotDenied):
        service._match_attempt(job, task_id='other-task', attempt=_ATTEMPT, now=_NOW)


def test_postgres_lock_and_committed_state_recheck():
    if os.getenv('KAORI_QA_POSTGRES_RESULT_ATTEMPT') != '1':
        pytest.skip('Requires disposable PostgreSQL CI fixture')
    from app import create_app
    from app.extensions.db import db
    from app.models.integration import IntegrationInstance
    from app.models.user import User

    app = create_app('testing')
    with app.app_context():
        engine = db.engine
        assert engine.dialect.name == 'postgresql'
        now = datetime.now(UTC)
        unique = uuid4().hex
        with Session(engine) as session, session.begin():
            user = User(username=f'qa-{unique}', email=f'{unique}@example.invalid')
            connection = IntegrationInstance(
                integration_type='configuration_automation',
                provider_key='ansible',
                adapter_key='ansible',
                name=f'qa-{unique}',
                enabled=False,
            )
            session.add_all([user, connection])
            session.flush()
            attempt = service.RemoteResultAttempt(user.id, connection.id, *('a' * 64,) * 5)
            values = _fields(now)
            values.update(
                requested_by_user_id=user.id,
                integration_instance_id=connection.id,
                scope_key=str(connection.id),
                resource_group=f'kubespray:remote-preflight-facts:{connection.id}',
                payload_json=attempt.parameters(),
                parameter_fingerprint=payload_fingerprint(attempt.parameters()),
            )
            job = JobExecution(**values)
            session.add(job)
            session.flush()
            job_id, task_id = job.id, job.celery_task_id

        attempted = Event()

        def contender():
            with Session(engine) as session, session.begin():
                session.execute(text("SET LOCAL lock_timeout = '500ms'"))
                attempted.set()
                with pytest.raises(OperationalError) as error:
                    service._lock_result_attempt(
                        session, job_id=job_id, task_id=task_id, attempt=attempt, now=now
                    )
                assert error.value.orig.pgcode == '55P03'
                session.rollback()

        with Session(engine) as session, session.begin():
            row, _ = service._lock_result_attempt(
                session, job_id=job_id, task_id=task_id, attempt=attempt, now=now
            )
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(contender)
                assert attempted.wait(5)
                future.result(timeout=10)
            # Fixture-only terminal write: not a production result consumer.
            row.status = 'partially_succeeded'
            row.completed_at = now
            row.active_deduplication_key = None

        with Session(engine) as session, session.begin():
            with pytest.raises(AutomationPilotDenied):
                service._lock_result_attempt(session, job_id=job_id, task_id=task_id, attempt=attempt, now=now)
            assert session.execute(select(JobExecution.status).where(JobExecution.id == job_id)).scalar_one() == (
                'partially_succeeded'
            )
