"""Actual disposable PostgreSQL staging, rollback and replay with synthetic signed authority."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from flask import current_app
from sqlalchemy import select, text

from app.infrastructure_automation import remote_result_key
from app.infrastructure_automation import remote_result_stage as service
from app.infrastructure_automation.remote_result_attempt import RemoteResultAttempt
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence
from app.infrastructure_automation.source import AutomationPilotDenied
from app.integrations.secrets_management.secrets_pki.providers.credential_version_proof import canonical_statement
from app.models.job import JobExecution
from app.models.notification import Notification
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from tests.integrations.test_remote_result_attempt_5559 import _fields
from tests.integrations.test_remote_result_handoff_5555 import _TARGETS, _payload, _wire


@pytest.fixture
def postgres_stage(monkeypatch):
    if os.getenv('KAORI_QA_POSTGRES_RESULT_ATTEMPT') != '1':
        pytest.skip('Requires disposable PostgreSQL CI fixture')
    from app import create_app
    from app.extensions.db import db
    from app.models.integration import IntegrationInstance
    from app.models.user import User

    app = create_app('testing')
    with app.app_context():
        assert db.engine.dialect.name == 'postgresql'
        now = datetime.now(UTC)
        unique = uuid4().hex
        session = db.session()
        with session.begin():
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
            attempt = RemoteResultAttempt(user.id, connection.id, *('a' * 64,) * 5)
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
            binding = attempt.binding(job.public_id)
        root, result = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
        measurement = RuntimeMeasurementEvidence(
            binding.runtime_evidence_fingerprint, now - timedelta(seconds=1), now + timedelta(seconds=40)
        )
        receipt = {
            'schema': 'kaori.automation.remote_result_key.v1',
            'state': 'active',
            'binding': asdict(binding),
            'public_key': result.public_key().public_bytes_raw().hex(),
            'issued_at': now.isoformat(),
            'expires_at': (now + timedelta(seconds=25)).isoformat(),
        }
        name = 'result-key-' + sha256(canonical_statement(asdict(binding))).hexdigest() + '.json'
        files = {'runtime-root.pub': root.public_key().public_bytes_raw().hex().encode(), name: _wire(root, receipt)}
        monkeypatch.setattr(remote_result_key, 'read_authority_file', lambda directory, filename: files.get(filename))
        payload = _payload()
        payload.update(
            binding=asdict(binding),
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=20)).isoformat(),
        )
        kwargs = {
            'job_id': job_id,
            'task_id': task_id,
            'attempt': attempt,
            'measurement': measurement,
            'targets': _TARGETS,
            'wire': _wire(result, payload),
        }
        yield session, kwargs, files, name


def _state(session, job_id):
    job = session.get(JobExecution, job_id, populate_existing=True)
    events = (
        session.execute(select(Notification).where(Notification.event_type == service.RESULT_EVENT)).scalars().all()
    )
    matching = [event for event in events if (event.metadata_json or {}).get('job_execution_id') == job_id]
    return job, matching


def test_postgres_result_stage_commit_and_replay(postgres_stage):
    session, kwargs, _, _ = postgres_stage
    with session.begin():
        fingerprint = service._stage_authenticated_result(**kwargs)
    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'partially_succeeded'
        assert job.result_summary_json['result_fingerprint'] == fingerprint
        assert job.result_summary_json['full_preflight_verified'] is False
        assert job.result_summary_json['remote_cessation_verified'] is False
        assert job.active_deduplication_key is None
        assert len(events) == 1 and not events[0].deck_visible
        with pytest.raises(AutomationPilotDenied):
            service._stage_authenticated_result(**kwargs)
    with session.begin():
        assert len(_state(session, kwargs['job_id'])[1]) == 1


@pytest.mark.parametrize('failure', ['outer_rollback', 'audit_error', 'revocation'])
def test_postgres_result_stage_atomic_rollback(postgres_stage, monkeypatch, failure):
    session, kwargs, files, name = postgres_stage
    original = service.stage_operational_activity

    def audit(**values):
        result = original(**values)
        if failure == 'audit_error':
            raise RuntimeError('synthetic audit error')
        if failure == 'revocation':
            del files[name]
        return result

    monkeypatch.setattr(service, 'stage_operational_activity', audit)
    with session.begin():
        if failure == 'outer_rollback':
            service._stage_authenticated_result(**kwargs)
            session.rollback()
        else:
            with pytest.raises(AutomationPilotDenied):
                service._stage_authenticated_result(**kwargs)
    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'running'
        assert job.result_summary_json is None
        assert job.active_deduplication_key
        assert events == []


@pytest.mark.parametrize('first_commit', [True, False])
def test_postgres_concurrent_signed_result_consumption(postgres_stage, first_commit):
    from app.extensions.db import db

    session, kwargs, _, _ = postgres_stage
    app = current_app._get_current_object()
    backend_pid = Queue(maxsize=1)

    def contender():
        with app.app_context():
            other = db.session()
            with other.begin():
                other.execute(text("SET LOCAL lock_timeout = '10s'"))
                backend_pid.put(other.execute(text('SELECT pg_backend_pid()')).scalar_one())
                try:
                    service._stage_authenticated_result(**kwargs)
                except AutomationPilotDenied:
                    return 'denied'
            return 'accepted'

    with ThreadPoolExecutor(max_workers=1) as executor:
        with session.begin():
            winner_pid = session.execute(text('SELECT pg_backend_pid()')).scalar_one()
            fingerprint = service._stage_authenticated_result(**kwargs)
            future = executor.submit(contender)
            waiting_pid = backend_pid.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                blockers = session.execute(
                    text('SELECT pg_blocking_pids(:pid)'), {'pid': waiting_pid}
                ).scalar_one()
                if winner_pid in blockers:
                    break
                sleep(0.02)
            else:
                pytest.fail('Competing PostgreSQL transaction did not wait on the first transaction')
            assert not future.done()
            if not first_commit:
                session.rollback()
        assert future.result(timeout=12) == ('denied' if first_commit else 'accepted')

    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'partially_succeeded'
        assert job.result_summary_json['result_fingerprint'] == fingerprint
        assert job.active_deduplication_key is None
        assert len(events) == 1
        assert not events[0].deck_visible
