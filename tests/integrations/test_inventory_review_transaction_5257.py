"""Real PostgreSQL transaction tests for inventory review; this does not implement Authentication."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from flask import Flask
from sqlalchemy import create_engine, text
from sqlalchemy.schema import CreateSchema, DropSchema

from app.extensions.db import db
from app.infrastructure_automation.kubernetes import inventory_publication_audit as service
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
from app.models.audit import AuditEvent
from app.models.notification import Notification
from app.models.rbac import Role
from app.models.user import User
from app.platform_operations.notifications.actors import system_actor_snapshot

_DSN = 'postgresql://postgres:postgres@127.0.0.1:55432/kaori_test'
_REF = InventoryStoreReference(1, 'openbao', 'cluster-fixture', 'kaori-automation', 3, 'a' * 64)
_INTENT = LocalInventoryStoreIntent(3, 1, 'cluster-fixture', 'kaori-automation', '10.0.0.0/16', '10.1.0.0/16')


@pytest.fixture
def review_store(monkeypatch):
    if (
        os.environ.get('APP_ENV') != 'testing'
        or os.environ.get('TEST_DATABASE_URL') != _DSN
        or os.environ.get('DATABASE_URL') != _DSN
    ):
        pytest.skip('requires the dedicated loopback PostgreSQL test fixture, never the KAORI runtime DB')
    admin = create_engine(_DSN, connect_args={'connect_timeout': 5})
    schema = f'qa_review_5257_{uuid4().hex}'
    created = False
    try:
        with admin.begin() as connection:
            assert connection.scalar(text('SELECT current_database()')) == 'kaori_test'
            connection.execute(CreateSchema(schema))
        created = True
        app = Flask(__name__)
        app.config.update(
            APP_ENV='development',
            SQLALCHEMY_DATABASE_URI=_DSN,
            SQLALCHEMY_ENGINE_OPTIONS={
                'isolation_level': 'READ COMMITTED',
                'connect_args': {'options': f'-c search_path={schema}', 'connect_timeout': 5},
            },
        )
        db.init_app(app)
        monkeypatch.setenv('APP_ENV', 'development')
        monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
        monkeypatch.setattr(service, 'reference_for_inventory_review', lambda _: _REF)
        monkeypatch.setattr(
            service, '_current_actor',
            lambda actor_id: SimpleNamespace(role_id=actor_id, auth_source='database', is_super_admin=actor_id == 1),
        )
        monkeypatch.setattr(service, '_assigned_reviewer_id', lambda _: 1)
        monkeypatch.setattr(service, 'actor_snapshot_for_user', lambda _: system_actor_snapshot())
        monkeypatch.setattr(service, 'url_for', lambda *args, **kwargs: '/inventory-preview')
        with app.app_context():
            try:
                db.Model.metadata.create_all(
                    bind=db.engine,
                    tables=[Role.__table__, User.__table__, AuditEvent.__table__, Notification.__table__],
                )
                db.session.add_all([
                    User(id=1, username='checker-fixture', email='checker@test.invalid'),
                    User(id=2, username='maker-fixture', email='maker@test.invalid'),
                ])
                # Marker only: models a caller write, not an Authentication proof or schema.
                db.session.execute(text('CREATE TABLE qa_caller_marker (id integer PRIMARY KEY, consumed boolean NOT NULL)'))
                db.session.execute(text('INSERT INTO qa_caller_marker VALUES (1, false)'))
                db.session.commit()
                pending = service.record_inventory_review_request(_INTENT, actor_id=2, expected_snapshot=_REF.fingerprint)
                request_id = AuditEvent.query.one().id
                db.session.rollback()
                yield app, pending['request_fingerprint'], request_id
            finally:
                db.session.remove()
                db.engine.dispose()
    finally:
        if created:
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()


def _stage_decision(expected_request, request_id):
    service.begin_security_review_transaction()
    db.session.execute(text('UPDATE qa_caller_marker SET consumed = true WHERE id = 1'))
    return service._stage_inventory_review_decision(
        _INTENT, actor_id=1, expected_request=expected_request, expected_request_event_id=request_id,
    )


def test_inventory_decision_rolls_back_with_caller_write(review_store):
    _, expected_request, request_id = review_store
    assert not _stage_decision(expected_request, request_id)['publication_authorized']
    db.session.rollback()
    assert db.session.scalar(text('SELECT consumed FROM qa_caller_marker WHERE id = 1')) is False
    assert AuditEvent.query.count() == Notification.query.count() == 1
    db.session.rollback()
    _stage_decision(expected_request, request_id)
    db.session.commit()
    assert db.session.scalar(text('SELECT consumed FROM qa_caller_marker WHERE id = 1')) is True
    assert AuditEvent.query.count() == Notification.query.count() == 2


def test_concurrent_inventory_decisions_commit_only_once(review_store):
    app, expected_request, request_id = review_store
    barrier = Barrier(2)

    def decide():
        with app.app_context():
            barrier.wait(timeout=5)
            try:
                result = _stage_decision(expected_request, request_id)
                db.session.commit()
                return result['review_event_id']
            except service.InventoryPublicationReviewDenied:
                db.session.rollback()
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: decide(), range(2)))
    assert sum(y is not None for y in outcomes) == 1
    assert AuditEvent.query.count() == Notification.query.count() == 2
