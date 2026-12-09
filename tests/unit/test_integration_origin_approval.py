"""Exact external origin contract (#5948); no outbound request."""

from asyncio import CancelledError
from types import SimpleNamespace

import pytest
from flask import Flask

from app.extensions.db import db
from app.integrations import origin_approval
from app.integrations.origin_approval import canonical_external_origin, require_origin_revision
from app.models.integration import IntegrationOriginApproval
from app.models.notification import Notification
from app.models.rbac import Role
from app.models.user import User

_APPROVED_ORIGIN = 'https://registry.example.test'


@pytest.fixture
def origin_store(monkeypatch):
    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    db.init_app(app)
    with app.app_context():
        tables = [Role.__table__, User.__table__, IntegrationOriginApproval.__table__, Notification.__table__]
        db.Model.metadata.create_all(bind=db.engine, tables=tables)
        role = Role(name='origin-operator', display_name='Origin Operator')
        db.session.add(role)
        db.session.flush()
        actor = User(username='origin-operator', email='operator@example.test', role_id=role.id)
        db.session.add(actor)
        db.session.flush()
        actor_id = actor.id
        db.session.commit()
        monkeypatch.setattr(
            origin_approval,
            'current_user',
            SimpleNamespace(
                id=actor_id,
                is_authenticated=True,
                has_permission=lambda key: key in {'integrations.manage', 'system.manage'},
            ),
        )
        yield


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        ('https://Harbor.example.internal:443/', 'https://harbor.example.internal'),
        ('https://192.168.10.20:8200', 'https://192.168.10.20:8200'),
    ],
)
def test_canonical_origin(value, expected):
    assert canonical_external_origin(value) == expected


@pytest.mark.parametrize(
    'value',
    [
        'http://host.example',
        'https://user@host.example',
        'https://host.example/path',
        'https://host.example?x=1',
        'https://host.example:0',
        'https://127.0.0.1',
        'https://169.254.169.254',
        'https://secret-store:8200',
        'https://localhost',
        'https://2130706433',
        'https://0x7f000001',
        'https://host.example.',
    ],
)
def test_unsafe_origin_denied(value):
    with pytest.raises(ValueError):
        canonical_external_origin(value)


def test_no_environment_fallback_outside_application(monkeypatch):
    monkeypatch.setenv('INTEGRATION_HARBOR_ALLOWED_ORIGINS', 'https://harbor.example.test')
    with pytest.raises(ValueError, match='Independent'):
        require_origin_revision('harbor', 'https://harbor.example.test')


@pytest.mark.parametrize('decision', ['create', 'renew', 'revoke'])
def test_interrupted_origin_decision_releases_transaction_and_preserves_committed_authority(
    origin_store, monkeypatch, decision
):
    baseline_revision = int(decision != 'create')
    if baseline_revision:
        origin_approval.decide_origin('harbor', _APPROVED_ORIGIN, approved=True, evidence_reference='initial receipt')
        assert Notification.query.one().deck_visible is False
        db.session.rollback()

    real_stage = origin_approval.stage_operational_activity
    interruption = CancelledError('synthetic cancellation after audit staging')
    observed = []

    def interrupt_after_staging(**kwargs):
        real_stage(**kwargs)
        db.session.flush()
        observed.append((kwargs['metadata']['revision'], Notification.query.count()))
        raise interruption

    monkeypatch.setattr(origin_approval, 'stage_operational_activity', interrupt_after_staging)
    with pytest.raises(CancelledError) as raised:
        origin_approval.decide_origin(
            'harbor', _APPROVED_ORIGIN, approved=decision != 'revoke', evidence_reference='interrupted receipt'
        )
    assert raised.value is interruption
    assert observed == [(baseline_revision + 1, baseline_revision + 1)]
    assert not db.session().in_transaction()

    assert Notification.query.count() == baseline_revision
    if baseline_revision:
        row = IntegrationOriginApproval.query.one()
        assert row.evidence_reference == 'initial receipt'
        assert require_origin_revision('harbor', _APPROVED_ORIGIN) == baseline_revision
    else:
        assert IntegrationOriginApproval.query.count() == 0
        with pytest.raises(ValueError, match='Independent integration origin approval is required'):
            require_origin_revision('harbor', _APPROVED_ORIGIN)
