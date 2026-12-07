"""Local registration rollback, using no live providers or credentials."""

from asyncio import CancelledError
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from flask import Flask

from app.extensions.db import db
from app.integrations.registry.providers.harbor.application import registration as harbor_proof
from app.integrations.registry.providers.harbor.application import service as harbor
from app.integrations.registry.providers.harbor.application.contracts import HarborRegistrationInput
from app.integrations.secrets_management.secrets_pki.providers.openbao import service as openbao
from app.models.harbor import HarborInstance
from app.models.integration import IntegrationInstance, IntegrationOriginApproval
from app.models.notification import Notification
from app.models.openbao import OpenBaoInstance
from app.models.rbac import Role
from app.models.user import User


@pytest.fixture
def registration_store():
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY='test-only',
        SQLALCHEMY_DATABASE_URI='sqlite://',
        INTEGRATION_CREDENTIAL_KEY=Fernet.generate_key().decode('ascii'),
    )
    db.init_app(app)
    with app.app_context():
        models = (
            Role,
            User,
            IntegrationInstance,
            IntegrationOriginApproval,
            HarborInstance,
            OpenBaoInstance,
            Notification,
        )
        db.Model.metadata.create_all(bind=db.engine, tables=[model.__table__ for model in models])
        yield db.session()


def test_interrupted_harbor_registration_discards_identity_and_provider_row(registration_store, monkeypatch):
    origin = 'https://harbor.example.test'
    values = HarborRegistrationInput(
        'Harbor test', 'development', None, origin, 'basic', 'fixture', 'synthetic', 5, True, False
    )
    registration_store.add(
        IntegrationOriginApproval(
            provider_key='harbor',
            origin=origin,
            approved=True,
            revision=1,
            actor_id=17,
            evidence_reference='synthetic-approval',
            updated_at=datetime.now(UTC),
        )
    )
    registration_store.commit()
    token = harbor_proof.issue_registration_proof(values=values, user_id=17, origin_revision=1)
    interruption = CancelledError('synthetic interruption before Harbor registration commit')

    def interrupt_after_flush():
        registration_store.flush()
        assert IntegrationInstance.query.count() == HarborInstance.query.count() == 1
        raise interruption

    monkeypatch.setattr(registration_store, 'commit', interrupt_after_flush)
    with pytest.raises(CancelledError) as raised:
        harbor.register_tested_harbor_instance(values=values, registration_proof=token, user_id=17)
    assert raised.value is interruption
    assert not registration_store.in_transaction()
    assert IntegrationInstance.query.count() == HarborInstance.query.count() == 0
    assert IntegrationOriginApproval.query.one().revision == 1


def test_interrupted_openbao_persistence_discards_identity_provider_and_audit(registration_store, monkeypatch):
    values = openbao.OpenBaoConnectionInput(
        'OpenBao test', 'internal', 'https://openbao.example.test', str(uuid4()), 'auth-fixture', 'role-fixture', ''
    )
    interruption = CancelledError('synthetic interruption before OpenBao registration commit')

    def interrupt_after_flush():
        registration_store.flush()
        assert IntegrationInstance.query.count() == OpenBaoInstance.query.count() == 1
        assert Notification.query.one().event_type == 'openbao_connection_registered'
        raise interruption

    monkeypatch.setattr(registration_store, 'commit', interrupt_after_flush)
    with pytest.raises(CancelledError) as raised:
        openbao._persist_connection(values, actor_id=None)
    assert raised.value is interruption
    assert not registration_store.in_transaction()
    assert IntegrationInstance.query.count() == OpenBaoInstance.query.count() == Notification.query.count() == 0
