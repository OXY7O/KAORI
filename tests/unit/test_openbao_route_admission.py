from types import SimpleNamespace

import pytest
from flask import Flask, url_for
from flask_login import LoginManager, UserMixin
from flask_wtf.csrf import generate_csrf
from werkzeug.datastructures import MultiDict

from app.integrations.secrets_management.secrets_pki.providers.openbao import routes


class FixtureOperator(UserMixin):
    def __init__(self, identity):
        self.id = identity

    def has_permission(self, permission):
        return self.id == '12' and permission == 'integrations.manage'


@pytest.mark.parametrize('operation', ['validate', 'refresh'])
@pytest.mark.parametrize(
    ('identity', 'form_state', 'connection_state', 'expected_status'),
    [
        (None, 'valid', 'active', 401),
        ('13', 'valid', 'active', 403),
        ('12', 'missing', 'active', 400),
        ('12', 'invalid', 'active', 400),
        ('12', 'duplicate', 'active', 400),
        ('12', 'valid', 'disabled', 404),
        ('12', 'valid', 'inactive', 404),
        ('12', 'valid', 'active', 303),
    ],
)
def test_registered_openbao_observation_route_guards(
    monkeypatch, operation, identity, form_state, connection_state, expected_status
):
    app = Flask('openbao-route-admission-fixture')
    app.config.update(SECRET_KEY='fixture-only', TESTING=True)
    LoginManager(app).user_loader(FixtureOperator)
    app.register_blueprint(routes.openbao_bp)

    @app.get('/fixture-csrf')
    def fixture_csrf():
        return generate_csrf()

    monkeypatch.setattr(routes, 'local_provider_enabled', lambda: True)
    reads = []
    enqueues = []

    def get_connection(instance_id):
        reads.append(instance_id)
        return SimpleNamespace(
            enabled=connection_state != 'disabled',
            integration_instance_id=31,
            integration_instance=SimpleNamespace(
                lifecycle_status='inactive' if connection_state == 'inactive' else 'active'
            ),
        )

    def fake_enqueue(label):
        def enqueue(**kwargs):
            enqueues.append((label, kwargs))
            return {}, True

        return enqueue

    monkeypatch.setattr(routes, 'get_connection', get_connection)
    monkeypatch.setattr(routes, 'enqueue_instance_validation', fake_enqueue('validate'))
    monkeypatch.setattr(routes, 'enqueue_runtime_health_refresh', fake_enqueue('refresh'))
    with app.test_request_context():
        endpoint = url_for('openbao.validate_connection', instance_id=9, operation=operation)
        detail = url_for('openbao.detail', instance_id=9)
    client = app.test_client()
    token = client.get('/fixture-csrf').get_data(as_text=True)
    if identity:
        with client.session_transaction() as session:
            session['_user_id'] = identity
    data = MultiDict({'csrf_token': token})
    if form_state == 'missing':
        data.clear()
    elif form_state == 'invalid':
        data['csrf_token'] = 'fixture-invalid'
    elif form_state == 'duplicate':
        data.add('csrf_token', token)

    response = client.post(endpoint, data=data, follow_redirects=False)
    assert response.status_code == expected_status
    assert reads == ([9] if expected_status in (303, 404) else [])
    if expected_status == 303:
        assert response.location == detail
        assert enqueues == [
            (operation, {'integration_type': 'secrets_pki', 'integration_instance_id': 31, 'requested_by_user_id': 12})
        ]
    else:
        assert not enqueues
