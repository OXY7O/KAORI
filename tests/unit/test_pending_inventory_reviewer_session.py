from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask, session
from flask_wtf.csrf import generate_csrf

from app.access.authentication.session_lifecycle import SessionPolicy
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent

ORIGIN = 'https://reviewer.localhost:5444'
CHECKER = 11
NOW = datetime(2026, 12, 21, 15, tzinfo=UTC)
COOKIE = '__Host-kaori-inventory-reviewer'


@pytest.fixture
def protected(monkeypatch):
    from scripts.devcontainer import inventory_editor_reviewer_confirmation as module
    from scripts.devcontainer import inventory_editor_reviewer_session as verifier

    intent = LocalInventoryStoreIntent(2, 1, 'fixture-cluster', 'kaori-automation', '10.0.0.0/16', '10.1.0.0/16')
    pending = module.PendingReviewerRequest(intent, 8, CHECKER, 19, 'b' * 64)
    owner = SimpleNamespace(auth_source='database', is_active=True, is_super_admin=True, is_admin_level=True,
                            deleted_at=None, auth_session_version=7, auth_session_issued_at=NOW - timedelta(minutes=2),
                            auth_session_activity_at=NOW - timedelta(minutes=1))
    load = Mock(return_value=owner)
    approve = Mock(return_value={'publication_authorized': False})
    monkeypatch.setattr(verifier, '_load_checker', load)
    monkeypatch.setattr(verifier, 'read_session_policy', SessionPolicy)
    monkeypatch.setattr(verifier, '_now', lambda: NOW)
    monkeypatch.setattr(module, 'commit_inventory_approval_with_proof', approve)
    app = verifier.create_authenticated_pending_reviewer_app(
        database_app=Flask('fixture-owner'), pending=pending, session_key=b'p' * 32,
    )

    @app.get('/test-issue')
    def issue():
        session.clear()
        session['_user_id'] = '11:7'
        session['_fresh'] = True
        session['auth_source'] = 'database'
        return {'csrf': generate_csrf()}

    return SimpleNamespace(app=app, load=load, approve=approve, owner=owner)


def test_protected_session_and_csrf_reach_pending_approval(protected):
    client = protected.app.test_client()
    issue = client.get('/test-issue', base_url=ORIGIN)
    cookie = issue.headers['Set-Cookie']
    assert cookie.startswith(COOKIE + '=')
    assert 'Secure' in cookie and 'HttpOnly' in cookie and 'SameSite=Strict' in cookie and 'Domain=' not in cookie
    result = client.post('/inventory-review/approve', base_url=ORIGIN,
                         headers={'Origin': ORIGIN, 'X-CSRF-Token': issue.json['csrf']}, data={'proof': 'z' * 43})
    assert result.status_code == 200
    assert result.json['publication_authorized'] is False
    protected.approve.assert_called_once()
    assert protected.approve.call_args.kwargs['session_generation'] == 7


@pytest.mark.parametrize('case', ['different-custody', 'wrong-csrf', 'revoked', 'expired', 'demoted', 'inactive'])
def test_protected_verifier_denies_before_deciding(protected, case):
    client = protected.app.test_client()
    csrf = client.get('/test-issue', base_url=ORIGIN).json['csrf']
    if case == 'different-custody':
        other = Flask('different-custody')
        other.secret_key = b'q' * 32
        serializer = other.session_interface.get_signing_serializer(other)
        assert serializer is not None
        fixture = serializer.dumps({'_user_id': '11:7', '_fresh': True, 'auth_source': 'database'})
        client.set_cookie(COOKIE, fixture, domain='reviewer.localhost')
    elif case == 'wrong-csrf':
        csrf = 'unmatched-test-token'
    elif case == 'revoked':
        protected.owner.auth_session_version = 8
    elif case == 'expired':
        protected.owner.auth_session_issued_at = NOW - timedelta(hours=5)
    elif case == 'demoted':
        protected.owner.is_super_admin = False
    else:
        protected.owner.is_active = False
    result = client.post('/inventory-review/approve', base_url=ORIGIN,
                         headers={'Origin': ORIGIN, 'X-CSRF-Token': csrf}, data={'proof': 'z' * 43})
    assert result.status_code == 403
    protected.approve.assert_not_called()
    if case in ('different-custody', 'wrong-csrf'):
        protected.load.assert_not_called()
