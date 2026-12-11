"""Disposable PostgreSQL activation admission replay and rollback checks."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import select

from app import create_app
from app.extensions.db import db
from app.infrastructure_automation import remote_runtime_consumption as service
from app.infrastructure_automation.remote_activation_request import _ACTION, _TARGET
from app.infrastructure_automation.remote_runtime_admission import RemoteRuntimeAdmissionEvidence
from app.models.audit import AuditEvent
from app.models.user import User

_USE = 'automation_remote_runtime_admission_use'


@pytest.fixture
def prepared_use(monkeypatch):
    if os.getenv('KAORI_QA_POSTGRES_RUNTIME_ADMISSION') != '1':
        pytest.skip('Requires disposable PostgreSQL runtime admission fixture')
    app = create_app('testing')
    unique = uuid4().hex
    fingerprint = unique * 2
    with app.app_context():
        assert db.engine.dialect.name == 'postgresql'
        with db.session.begin():
            maker = User(username=f'maker-{unique}', email=f'maker-{unique}@example.invalid')
            checker = User(username=f'checker-{unique}', email=f'checker-{unique}@example.invalid')
            db.session.add_all([maker, checker])
            db.session.flush()
            scope = {
                'connection_id': maker.id,
                'maker_id': maker.id,
                'checker_id': checker.id,
                'request_fingerprint': fingerprint,
                'worker_identity': 'automation@qa',
                'runtime_identity': 'container:qa',
            }
            db.session.add(
                AuditEvent(
                    actor_user_id=maker.id,
                    target_type=_TARGET,
                    target_id=str(maker.id),
                    action=_ACTION,
                    summary='Synthetic activation request',
                    metadata_json={'request_fingerprint': fingerprint},
                )
            )
    evidence = RemoteRuntimeAdmissionEvidence('c' * 64, 'd' * 64, datetime.now(UTC) + timedelta(seconds=45))
    monkeypatch.setattr(service, 'read_current_remote_runtime_admission', lambda **_: evidence)
    return app, scope, evidence


def _audit(scope):
    return list(
        db.session.execute(
            select(AuditEvent).where(
                AuditEvent.target_type == _USE, AuditEvent.target_id == scope['request_fingerprint']
            )
        ).scalars()
    )


def test_commit_one_use_and_reject_replay(prepared_use):
    app, scope, evidence = prepared_use
    with app.app_context():
        with db.session.begin():
            token = service._stage_runtime_admission_use(**scope)
            assert token and len(token) == 64
        with db.session.begin():
            assert service._stage_runtime_admission_use(**scope) is None
            (event,) = _audit(scope)
            assert event.actor_user_id == scope['checker_id']
            assert event.metadata_json['admission_fingerprint'] == evidence.fingerprint
            assert event.metadata_json['consumption_fingerprint'] == token
            assert all(
                event.metadata_json[key] is False
                for key in ('runtime_activation_authorized', 'execution_authorized', 'mutation_authorized')
            )


def test_rollback_leaves_no_consumption(prepared_use):
    app, scope, _ = prepared_use
    with app.app_context():
        transaction = db.session.begin()
        assert service._stage_runtime_admission_use(**scope)
        transaction.rollback()
        with db.session.begin():
            assert _audit(scope) == []
            assert service._stage_runtime_admission_use(**scope)


def test_simultaneous_consumers_only_one_wins(prepared_use):
    app, scope, _ = prepared_use
    barrier = Barrier(2, timeout=5)

    def consume():
        with app.app_context(), db.session.begin():
            barrier.wait()
            return service._stage_runtime_admission_use(**scope)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [f.result(timeout=15) for f in [executor.submit(consume), executor.submit(consume)]]
    assert sum(result is not None for result in results) == 1
    with app.app_context(), db.session.begin():
        assert len(_audit(scope)) == 1


def test_revoked_during_readback_rolls_back_the_staged_audit(prepared_use, monkeypatch):
    app, scope, evidence = prepared_use
    replies = iter((evidence, evidence, None))
    monkeypatch.setattr(service, 'read_current_remote_runtime_admission', lambda **_: next(replies))
    with app.app_context(), db.session.begin():
        assert service._stage_runtime_admission_use(**scope) is None
        assert _audit(scope) == []


def test_foreign_request_and_expired_evidence_do_not_write(prepared_use, monkeypatch):
    app, scope, evidence = prepared_use
    with app.app_context(), db.session.begin():
        assert service._stage_runtime_admission_use(**{**scope, 'request_fingerprint': 'f' * 64}) is None
        monkeypatch.setattr(
            service,
            'read_current_remote_runtime_admission',
            lambda **_: replace(evidence, expires_at=datetime.now(UTC) - timedelta(seconds=1)),
        )
        assert service._stage_runtime_admission_use(**scope) is None
        assert _audit(scope) == []


def test_requires_caller_owned_transaction(prepared_use):
    app, scope, _ = prepared_use
    with app.app_context():
        assert service._stage_runtime_admission_use(**scope) is None
