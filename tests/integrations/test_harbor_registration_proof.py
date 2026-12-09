from __future__ import annotations

from dataclasses import replace

import pytest
from flask import Flask

from app.integrations.registry.providers.harbor.application import registration
from app.integrations.registry.providers.harbor.application.contracts import HarborRegistrationInput


@pytest.fixture(autouse=True)
def approved_origin(monkeypatch):
    monkeypatch.setattr(registration, 'require_origin_revision', lambda provider, endpoint: 7)


def _values() -> HarborRegistrationInput:
    return HarborRegistrationInput(
        name='Harbor Production',
        environment='production',
        description='Primary read-only Registry provider',
        endpoint='https://harbor.example.test',
        auth_type='basic',
        username='robot$kaori',
        password='registration-secret',
        timeout=5,
        verify_ssl=True,
        enabled=True,
    )


def _app() -> Flask:
    app = Flask(__name__)
    app.config['SECRET_KEY'] = 'test-only-secret-key'
    return app


def test_registration_proof_accepts_same_user_and_effective_payload() -> None:
    values = _values()

    with _app().app_context():
        token = registration.issue_registration_proof(values=values, user_id=17, origin_revision=7)
        verified, message = registration.verify_registration_proof(
            token=token,
            values=values,
            user_id=17,
        )

    assert verified is True
    assert message == ''


def test_registration_proof_is_invalid_after_connection_settings_change() -> None:
    values = _values()

    with _app().app_context():
        token = registration.issue_registration_proof(values=values, user_id=17, origin_revision=7)
        verified, message = registration.verify_registration_proof(
            token=token,
            values=replace(values, endpoint='https://harbor-secondary.example.test'),
            user_id=17,
        )

    assert verified is False
    assert message == 'Connection settings changed after testing. Run Test Connection again.'


def test_registration_proof_is_bound_to_submitting_user() -> None:
    values = _values()

    with _app().app_context():
        token = registration.issue_registration_proof(values=values, user_id=17, origin_revision=7)
        verified, message = registration.verify_registration_proof(
            token=token,
            values=values,
            user_id=23,
        )

    assert verified is False
    assert message == 'The connection test belongs to another session. Run Test Connection again.'


def test_registration_proof_expires_before_registration(monkeypatch) -> None:
    values = _values()

    with _app().app_context():
        token = registration.issue_registration_proof(values=values, user_id=17, origin_revision=7)
        monkeypatch.setattr(registration, 'REGISTRATION_PROOF_MAX_AGE_SECONDS', -1)
        verified, message = registration.verify_registration_proof(
            token=token,
            values=values,
            user_id=17,
        )

    assert verified is False
    assert message == 'The successful connection test expired. Run Test Connection again.'


def test_registration_proof_is_bound_to_instance_ca() -> None:
    values = _values()
    with _app().app_context():
        token = registration.issue_registration_proof(values=values, user_id=17, origin_revision=7)
        verified, _ = registration.verify_registration_proof(
            token=token,
            values=replace(values, tls_ca_pem='different-public-ca'),
            user_id=17,
        )
    assert verified is False


def test_registration_proof_rejects_changed_origin_revision(monkeypatch):
    values = _values()
    with _app().app_context():
        token = registration.issue_registration_proof(values=values, user_id=17, origin_revision=7)
        monkeypatch.setattr(registration, 'require_origin_revision', lambda provider, endpoint: 9)
        verified, message = registration.verify_registration_proof(token=token, values=values, user_id=17)
    assert not verified
    assert 'Origin approval changed' in message


def test_registration_proof_rejects_revoked_origin(monkeypatch):
    values = _values()

    def revoked(provider, endpoint):
        raise ValueError('Independent integration origin approval is required.')

    with _app().app_context():
        token = registration.issue_registration_proof(values=values, user_id=17, origin_revision=7)
        monkeypatch.setattr(registration, 'require_origin_revision', revoked)
        verified, message = registration.verify_registration_proof(token=token, values=values, user_id=17)
    assert not verified
    assert 'Origin approval changed' in message


def test_registration_proof_not_issued_if_origin_changed_during_probe(monkeypatch):
    monkeypatch.setattr(registration, 'require_origin_revision', lambda provider, endpoint: 8)
    with _app().app_context(), pytest.raises(ValueError, match='Origin approval changed during testing'):
        registration.issue_registration_proof(values=_values(), user_id=17, origin_revision=7)


def test_registration_proof_without_origin_revision_is_rejected():
    values = _values()
    with _app().app_context():
        token = registration._serializer().dumps(
            {'user_id': 17, 'fingerprint': registration._input_fingerprint(values)}
        )
        verified, message = registration.verify_registration_proof(token=token, values=values, user_id=17)
    assert not verified
    assert 'Origin approval changed' in message


@pytest.mark.parametrize('outcome', ('accepted', 'rejected', 'failure'))
def test_registration_transaction_preserves_origin_lock(monkeypatch, outcome):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.integrations.registry.providers.harbor.application import service

    events = []
    store = Mock()
    store.rollback.side_effect = lambda: events.append('rollback')
    instance = object()

    def lock(key):
        assert key == 'integration-origin:harbor:https://harbor.example.test'
        events.append('lock')

    def verify(**kwargs):
        assert kwargs['user_id'] == 17
        assert kwargs['token'] == 'fixture-proof'
        events.append('proof')
        return outcome != 'rejected', 'rejected'

    def create(values):
        assert values.endpoint == 'https://harbor.example.test'
        events.append('create')
        if outcome == 'failure':
            raise ValueError('Registration rejected')
        return instance

    monkeypatch.setattr(service, 'db', SimpleNamespace(session=store))
    monkeypatch.setattr(service, 'acquire_resource_admission_locks', lock)
    monkeypatch.setattr(service, 'verify_registration_proof', verify)
    monkeypatch.setattr(service, 'create_harbor_instance', create)

    def execute():
        return service.register_tested_harbor_instance(
            values=_values(),
            registration_proof='fixture-proof',
            user_id=17,
        )

    if outcome == 'accepted':
        assert execute() == (instance, '')
        assert events == ['lock', 'proof', 'create']
    elif outcome == 'rejected':
        assert execute() == (None, 'rejected')
        assert events == ['lock', 'proof', 'rollback']
    else:
        with pytest.raises(ValueError):
            execute()
        assert events == ['lock', 'proof', 'create', 'rollback']
