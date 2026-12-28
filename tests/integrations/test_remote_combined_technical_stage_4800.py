"""Candidate-only transaction staging; disposable PostgreSQL, never a live application DB."""

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select
from test_remote_combined_technical_result_4800 import _binding
from test_remote_combined_technical_stream_4800 import _combined, _feed
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _NOW, _TARGETS, _envelope

from app.infrastructure_automation import remote_combined_technical_stage as service
from app.infrastructure_automation.remote_combined_technical_binding import COMBINED_TECHNICAL_RESULT_OPERATION
from app.infrastructure_automation.remote_combined_technical_context import CombinedTechnicalContextSnapshot
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedWorkerAuthority,
    CombinedWorkerSession,
    combined_start_statement,
)
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.job import JobExecution
from app.models.notification import Notification
from tests.integrations.test_remote_result_attempt_5559 import _fields


def _job_fields(binding, now):
    fields = _fields(now)
    fields.update(
        public_id=binding.job_public_id,
        operation=COMBINED_TECHNICAL_RESULT_OPERATION,
        requested_by_user_id=binding.actor_id,
        integration_instance_id=binding.connection_id,
        scope_key=str(binding.connection_id),
        resource_group=f'kubespray:combined-technical-preflight:{binding.connection_id}',
        payload_json=binding.parameters(),
        parameter_fingerprint=binding.statement()['parameter_fingerprint'],
        expires_at=now + timedelta(seconds=40),
    )
    return fields


def test_candidate_job_matches_only_exact_technical_scope():
    binding = _binding()
    job = SimpleNamespace(**_job_fields(binding, _NOW))
    assert service._match_combined_technical_attempt(job, task_id=job.celery_task_id, binding=binding, now=_NOW)
    for change in (
        {'operation': 'automation_remote_preflight_facts'},
        {'operation': 'automation_kubespray_host_preflight'},
        {'requested_by_user_id': 15},
        {'attempt_count': 2},
        {'status': 'succeeded'},
        {'resource_group': 'other'},
        {'parameter_fingerprint': 'a' * 64},
        {'result_type': 'other'},
        {'cancel_requested_at': _NOW},
    ):
        altered = SimpleNamespace(**{**_job_fields(binding, _NOW), **change})
        with pytest.raises(AutomationPilotDenied):
            service._match_combined_technical_attempt(
                altered, task_id=altered.celery_task_id, binding=binding, now=_NOW
            )


@pytest.fixture
def postgres_fixture(monkeypatch):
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
            context = replace(_context(), connection_id=connection.id)
            binding = replace(
                _binding(),
                actor_id=user.id,
                connection_id=connection.id,
                job_public_id=str(uuid4()),
                target_review_fingerprint=context.fingerprint(_TARGETS),
            )
            job = JobExecution(**_job_fields(binding, now))
            session.add(job)
            session.flush()
            job_id, task_id = job.id, job.celery_task_id
        root, reviewer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
        started = now - timedelta(seconds=1)
        expires = now + timedelta(seconds=40)
        worker = CombinedWorkerSession(binding, _TARGETS, task_id, started, expires)
        offer = worker.offer()
        receipt = _envelope(
            {
                'schema': 'kaori.automation.combined_technical_result_key.v1',
                'purpose': 'combined_technical_observation_result',
                'state': 'active',
                'binding': binding.statement(),
                'public_key': offer.public_key.hex(),
                'issued_at': now.isoformat(),
                'expires_at': expires.isoformat(),
            },
            root,
        )
        owner = CombinedWorkerAuthority(
            binding.statement()['parameter_fingerprint'],
            task_id,
            root.public_key().public_bytes_raw(),
            receipt,
            reviewer.public_key().public_bytes_raw(),
            'e' * 64,
        )
        statement = combined_start_statement(binding, task_id, owner, started, expires)
        proof = reviewer.sign(statement)
        assert worker.accept_start(statement, proof, read_current=lambda: owner, now=now)
        wire = worker.finish(
            _feed(_combined()).finish(status='successful', rc=0),
            read_current=lambda: owner,
            clock=lambda: now,
        )
        assert wire is not None
        profile, policy = combined_technical_source_policy_blobs()
        source = CombinedTechnicalSourceReview(
            TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
        )
        # Explicit fixture-only canonical readback. Context drift is covered separately;
        # this test exercises actual locked PostgreSQL writes, not provider authority.
        target_snapshot = CombinedTechnicalContextSnapshot(
            context, _TARGETS, context.fingerprint(_TARGETS), source.revision, 'a' * 40, expires
        )
        monkeypatch.setattr(service, 'read_combined_technical_context', lambda **kwargs: target_snapshot)
        active = [
            service.CombinedTechnicalStageAuthority(
                context, binding.attempt_authority_fingerprint, owner, proof, source
            )
        ]
        kwargs = {
            'job_id': job_id,
            'task_id': task_id,
            'binding': binding,
            'targets': _TARGETS,
            'wire': wire,
            'read_current_authority': lambda: active[0],
        }
        yield session, kwargs, active


def _state(session, job_id):
    job = session.get(JobExecution, job_id, populate_existing=True)
    rows = (
        session.execute(select(Notification).where(Notification.event_type == service.COMBINED_TECHNICAL_RESULT_EVENT))
        .scalars()
        .all()
    )
    events = [row for row in rows if (row.metadata_json or {}).get('job_execution_id') == job_id]
    return job, events


def test_postgres_stage_commits_redacted_partial_and_replay_is_denied(postgres_fixture):
    session, kwargs, _active = postgres_fixture
    with session.begin():
        fingerprint = service.stage_combined_technical_result(**kwargs)
    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'partially_succeeded'
        assert job.result_type == service.COMBINED_TECHNICAL_RESULT_TYPE
        assert job.result_type != 'automation_kubespray_host_preflight_v1'
        assert job.result_summary_json['result_fingerprint'] == fingerprint
        assert job.result_summary_json['full_preflight_verified'] is False
        assert job.result_summary_json['os_supported_hosts'] == 3
        assert job.result_summary_json['capacity_qualified_hosts'] == 3
        assert job.result_summary_json['execution_authorized'] is False
        assert job.active_deduplication_key is None
        assert '172.20.10' not in str(job.result_summary_json)
        assert len(events) == 1 and not events[0].deck_visible
        with pytest.raises(AutomationPilotDenied):
            service.stage_combined_technical_result(**kwargs)


@pytest.mark.parametrize('failure', ['outer_rollback', 'audit_error', 'revoked'])
def test_postgres_stage_atomic_rollback_if_authority_or_audit_changes(postgres_fixture, monkeypatch, failure):
    session, kwargs, active = postgres_fixture
    original = service.stage_operational_activity

    def audit(**values):
        result = original(**values)
        if failure == 'audit_error':
            raise RuntimeError('fixture audit error')
        if failure == 'revoked':
            active[0] = None
        return result

    monkeypatch.setattr(service, 'stage_operational_activity', audit)
    with session.begin():
        if failure == 'outer_rollback':
            service.stage_combined_technical_result(**kwargs)
            session.rollback()
        else:
            with pytest.raises(AutomationPilotDenied):
                service.stage_combined_technical_result(**kwargs)
    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'running'
        assert job.result_summary_json is None
        assert job.active_deduplication_key
        assert events == []


@pytest.mark.parametrize('first_commit', [True, False])
def test_postgres_concurrent_technical_consumption_has_one_durable_winner(postgres_fixture, first_commit):
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue
    from time import monotonic, sleep

    from flask import current_app
    from sqlalchemy import text

    from app.extensions.db import db

    session, kwargs, _active = postgres_fixture
    app = current_app._get_current_object()
    backend_pid = Queue(maxsize=1)

    def contender():
        with app.app_context():
            other = db.session()
            with other.begin():
                other.execute(text("SET LOCAL lock_timeout = '10s'"))
                backend_pid.put(other.execute(text('SELECT pg_backend_pid()')).scalar_one())
                try:
                    service.stage_combined_technical_result(**kwargs)
                except AutomationPilotDenied:
                    return 'denied'
                return 'accepted'

    with ThreadPoolExecutor(max_workers=1) as executor:
        with session.begin():
            winner = session.execute(text('SELECT pg_backend_pid()')).scalar_one()
            fingerprint = service.stage_combined_technical_result(**kwargs)
            future = executor.submit(contender)
            waiting = backend_pid.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                if winner in session.execute(text('SELECT pg_blocking_pids(:pid)'), {'pid': waiting}).scalar_one():
                    break
                sleep(0.02)
            else:
                pytest.fail('Competing transaction did not wait for the exact technical job lock')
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


def test_unwired_combined_operation_is_reserved_from_generic_job_lifecycle():
    from app.platform_operations.jobs.service import (
        JobDomainReconciliationRequired,
        _require_generic_lifecycle,
        require_generic_job_creation,
    )

    with pytest.raises(JobDomainReconciliationRequired):
        require_generic_job_creation(COMBINED_TECHNICAL_RESULT_OPERATION)
    with pytest.raises(JobDomainReconciliationRequired):
        _require_generic_lifecycle(SimpleNamespace(operation=COMBINED_TECHNICAL_RESULT_OPERATION))


def test_postgres_combined_commit_refuses_missing_or_tampered_start_proof(postgres_fixture):
    session, kwargs, active = postgres_fixture
    active[0] = replace(active[0], reviewer_start_signature=bytes(64))
    with session.begin():
        with pytest.raises(AutomationPilotDenied):
            service.stage_combined_technical_result(**kwargs)
    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'running' and job.result_summary_json is None
        assert not events


def test_postgres_rejects_canonical_target_drift_after_audit(postgres_fixture, monkeypatch):
    session, kwargs, _active = postgres_fixture
    original = service.read_combined_technical_context
    calls = 0

    def current(**values):
        nonlocal calls
        calls += 1
        return original(**values) if calls == 1 else None

    monkeypatch.setattr(service, 'read_combined_technical_context', current)
    with session.begin():
        with pytest.raises(AutomationPilotDenied):
            service.stage_combined_technical_result(**kwargs)
    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'running' and job.result_summary_json is None
        assert not events
