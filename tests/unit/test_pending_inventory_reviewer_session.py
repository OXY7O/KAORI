from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask, session
from flask_wtf.csrf import generate_csrf

from app.access.authentication.action_proof import ActionProofDenied, InventoryDecisionProofBinding
from app.access.authentication.session_lifecycle import SessionPolicy
from app.infrastructure_automation.kubernetes.inventory_review_confirmation import InventoryReviewSnapshot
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
    expiry = NOW + timedelta(minutes=1)
    snapshot = InventoryReviewSnapshot('e' * 64, 1, 2)
    observe = Mock(return_value=(InventoryDecisionProofBinding(CHECKER, 7, 'a' * 64), expiry, snapshot))
    monkeypatch.setattr(verifier, '_load_checker', load)
    monkeypatch.setattr(verifier, 'read_session_policy', SessionPolicy)
    monkeypatch.setattr(verifier, '_now', lambda: NOW)
    monkeypatch.setattr(module, 'commit_inventory_approval_with_proof', approve)
    app = verifier.create_login_enabled_pending_reviewer_app(
        database_app=Flask('fixture-owner'), pending=pending, session_key=b'p' * 32,
        observe_snapshot=observe,
    )

    @app.get('/test-issue')
    def issue():
        session.clear()
        session['_user_id'] = '11:7'
        session['_fresh'] = True
        session['auth_source'] = 'database'
        return {'csrf': generate_csrf()}

    return SimpleNamespace(app=app, load=load, approve=approve, owner=owner, observe=observe, expiry=expiry,
                           pending=pending)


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
    assert client.get_cookie(COOKIE, domain='reviewer.localhost') is None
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


def test_protected_session_projects_only_current_reviewer_snapshot(protected):
    client = protected.app.test_client()
    response = client.get('/inventory-review/session', base_url=ORIGIN)
    assert response.json['authenticated'] is False and 'snapshot' not in response.json
    protected.observe.assert_not_called()
    client.get('/test-issue', base_url=ORIGIN)
    response = client.get('/inventory-review/session', base_url=ORIGIN)
    assert response.status_code == 200
    assert response.json['authenticated'] is True and response.json['review_state'] == 'current'
    assert response.json['snapshot'] == {
        'connection_id': 2, 'request_event_id': 19, 'request_fingerprint': 'b' * 64,
        'pod_cidr': '10.0.0.0/16', 'service_cidr': '10.1.0.0/16',
        'expires_at': protected.expiry.isoformat(), 'inventory_fingerprint': 'e' * 64,
        'control_planes': 1, 'workers': 2,
    }
    protected.observe.assert_called_once_with(
        checker_id=CHECKER, session_generation=7, request_event_id=19, expected_request='b' * 64,
    )
    assert 'proof' not in response.json
    protected.approve.assert_not_called()


@pytest.mark.parametrize('case', [
    'revoked', 'refused', 'unavailable', 'wrong-actor', 'wrong-generation', 'expired', 'invalid-topology', 'invalid-fingerprint',
])
def test_protected_session_never_projects_unverified_snapshot(protected, case):
    client = protected.app.test_client()
    client.get('/test-issue', base_url=ORIGIN)
    if case == 'revoked':
        protected.owner.auth_session_version = 8
    elif case == 'refused':
        protected.observe.side_effect = ActionProofDenied('fixture refusal')
    elif case == 'unavailable':
        protected.observe.side_effect = OSError('fixture transport failure')
    else:
        protected.observe.return_value = (
            InventoryDecisionProofBinding(12 if case == 'wrong-actor' else CHECKER,
                                          8 if case == 'wrong-generation' else 7, 'a' * 64),
            NOW if case == 'expired' else protected.expiry,
            InventoryReviewSnapshot('invalid' if case == 'invalid-fingerprint' else 'e' * 64,
                                    2 if case == 'invalid-topology' else 1, 2),
        )
    response = client.get('/inventory-review/session', base_url=ORIGIN)
    assert response.status_code == 200 and 'snapshot' not in response.json
    if case == 'revoked':
        assert response.json['authenticated'] is False
        protected.observe.assert_not_called()
    else:
        assert response.json['review_state'] == ('unavailable' if case == 'unavailable' else 'not_current')
    protected.approve.assert_not_called()


def test_protected_cookie_cannot_follow_the_editor_into_another_request(protected):
    from dataclasses import replace

    from scripts.devcontainer import inventory_editor_reviewer_session as verifier

    original = protected.app.test_client()
    original.get('/test-issue', base_url=ORIGIN)
    old_cookie = original.get_cookie(COOKIE, domain='reviewer.localhost')
    assert old_cookie is not None
    assert original.get('/inventory-review/session', base_url=ORIGIN).json['authenticated'] is True
    protected.observe.reset_mock()
    replacement = verifier.create_login_enabled_pending_reviewer_app(
        database_app=Flask('fixture-owner'), pending=replace(
            protected.pending, request_event_id=20, request_fingerprint='c' * 64,
        ), session_key=b'p' * 32, observe_snapshot=protected.observe,
    )
    client = replacement.test_client()
    client.set_cookie(COOKIE, old_cookie.value, domain='reviewer.localhost')
    state = client.get('/inventory-review/session', base_url=ORIGIN).json
    assert state['authenticated'] is False and 'snapshot' not in state
    protected.observe.assert_not_called()
    protected.approve.assert_not_called()


def test_review_topology_comes_from_the_fingerprinted_document(monkeypatch):
    from app.infrastructure_automation.kubernetes import inventory_store

    reference = object()
    intent = object()
    source = Mock(return_value=(reference, {'hosts': [
        {'role': 'control_plane'}, {'role': 'worker'}, {'role': 'worker'},
    ]}))
    monkeypatch.setattr(inventory_store, '_review_reference_and_document', source)
    assert inventory_store.reference_and_topology_for_inventory_review(intent) == (reference, 1, 2)
    source.assert_called_once_with(intent)


def test_canonical_review_renders_shared_snapshot_and_requires_explicit_decision(protected):
    from scripts.devcontainer import inventory_editor_reviewer_session as verifier

    confirm = Mock(return_value='z' * 43)
    application = verifier.create_login_enabled_pending_reviewer_app(
        database_app=Flask('canonical-fixture'), pending=protected.pending, session_key=b'p' * 32,
        observe_snapshot=protected.observe, confirm_identity=confirm, canonical_browser=True,
    )

    @application.get('/test-canonical-session')
    def issue():
        session.clear()
        session['_user_id'] = '11:7'
        session['_fresh'] = True
        session['auth_source'] = 'database'
        return {'csrf': generate_csrf()}

    client = application.test_client()
    origin = 'https://localhost:5443'
    path = '/platform-operations/infrastructure-automation/2/inventory-preview?request_event=19'
    response = client.get(path, base_url=origin)
    assert response.status_code == 200
    assert b'protected-inventory-sign-in' in response.data and b'10.0.0.0/16' not in response.data
    protected.observe.assert_not_called()
    assert client.get(path, base_url=ORIGIN).status_code == 403
    assert client.get(path, base_url=origin, headers={'X-Forwarded-Host': 'localhost:5443'}).status_code == 403
    assert client.get(path.replace('19', '20'), base_url=origin).status_code == 404
    csrf = client.get('/test-canonical-session', base_url=origin).json['csrf']
    response = client.get(path, base_url=origin)
    assert response.status_code == 200
    assert b'10.0.0.0/16' in response.data and b'e' * 64 in response.data
    assert b'protected-inventory-confirm' in response.data and b'protected-inventory-approve' in response.data
    assert b'protected-inventory-sign-in' not in response.data
    assert "form-action 'none'" in response.headers['Content-Security-Policy']
    assert response.headers['Cache-Control'] == 'no-store'
    assert client.get('/static/js/protected_inventory_review.js', base_url=origin).status_code == 200
    assert client.get('/static/js/auth_login.js', base_url=origin).status_code == 404
    protected.approve.assert_not_called()
    confirm.assert_not_called()
    headers = {'Origin': origin, 'X-CSRF-Token': csrf}
    confirmed = client.post('/inventory-review/confirm-identity', base_url=origin, headers=headers,
                            data={'password': 'fixture', 'totp_code': '123456'})
    assert confirmed.status_code == 200
    confirm.assert_called_once()
    protected.approve.assert_not_called()
    decided = client.post('/inventory-review/approve', base_url=origin, headers=headers,
                          data={'proof': confirmed.json['proof']})
    assert decided.status_code == 200 and decided.json['publication_authorized'] is False
    protected.approve.assert_called_once()
    assert client.get_cookie(COOKIE, domain='localhost') is None


def test_legacy_transport_does_not_serve_canonical_browser_page(protected):
    path = '/platform-operations/infrastructure-automation/2/inventory-preview?request_event=19'
    assert protected.app.test_client().get(path, base_url=ORIGIN).status_code == 404


def test_canonical_browser_rejects_session_copied_from_legacy_transport(protected):
    from scripts.devcontainer import inventory_editor_reviewer_session as verifier

    original = protected.app.test_client()
    original.get('/test-issue', base_url=ORIGIN)
    old_cookie = original.get_cookie(COOKIE, domain='reviewer.localhost')
    assert old_cookie is not None
    canonical = verifier.create_login_enabled_pending_reviewer_app(
        database_app=Flask('canonical-fixture'), pending=protected.pending, session_key=b'p' * 32,
        observe_snapshot=protected.observe, canonical_browser=True,
    ).test_client()
    canonical.set_cookie(COOKIE, old_cookie.value, domain='localhost')
    response = canonical.get('/inventory-review/session', base_url='https://localhost:5443')
    assert response.json['authenticated'] is False and 'snapshot' not in response.json
    protected.observe.assert_not_called()
    protected.approve.assert_not_called()


def test_canonical_application_reuses_protected_cookie_without_editor_fallback(protected):
    """Same origin is not the same signing authority; a forged editor cookie must fail."""
    from app.access.authentication.protected_review_session import configure_protected_inventory_session

    editor = Flask('mutable-editor')
    editor.secret_key = 'editor-only-cookie-key'
    old = editor.session_interface.get_signing_serializer(editor)
    assert old is not None
    forged = old.dumps({'_user_id': '11:7', '_fresh': True, 'auth_source': 'database'})
    canonical = Flask('immutable-canonical-application')
    canonical.secret_key = editor.secret_key
    canonical.config['SECRET_KEY_FALLBACKS'] = [editor.secret_key]
    canonical.config['WTF_CSRF_SECRET_KEY'] = editor.secret_key
    canonical.config['REMEMBER_COOKIE_NAME'] = 'ordinary-editor-remember'
    configure_protected_inventory_session(
        canonical, editor_signing_key=editor.secret_key, session_key=b'p' * 32,
        connection_id=2, checker_id=11, request_event_id=19, request_fingerprint='b' * 64,
        canonical_browser=True,
    )
    assert canonical.config['SESSION_COOKIE_NAME'] == COOKIE
    assert canonical.config['SECRET_KEY_FALLBACKS'] == []
    assert canonical.config['WTF_CSRF_SECRET_KEY'] == canonical.secret_key
    assert canonical.config['REMEMBER_COOKIE_NAME'] != 'ordinary-editor-remember'
    assert canonical.secret_key != protected.app.secret_key
    assert canonical.secret_key != editor.secret_key

    @canonical.get('/session')
    def read_session():
        return {'admitted': session.get('_user_id') == '11:7'}

    @canonical.get('/fixture-login')
    def issue_session():
        session.update(_user_id='11:7', _fresh=True, auth_source='database')
        return {'admitted': True}

    client = canonical.test_client()
    client.set_cookie(COOKIE, forged, domain='localhost', secure=True)
    assert client.get('/session', base_url='https://localhost:5443').json == {'admitted': False}
    assert client.get('/fixture-login', base_url='https://localhost:5443').json == {'admitted': True}
    assert client.get('/session', base_url='https://localhost:5443').json == {'admitted': True}
    bound = client.get_cookie(COOKIE, domain='localhost')
    assert bound is not None
    next_request = Flask('next-canonical-review')
    configure_protected_inventory_session(
        next_request, editor_signing_key=editor.secret_key, session_key=b'p' * 32,
        connection_id=2, checker_id=11, request_event_id=20, request_fingerprint='c' * 64,
        canonical_browser=True,
    )
    next_request.add_url_rule('/session', view_func=read_session)
    other = next_request.test_client()
    other.set_cookie(COOKIE, bound.value, domain='localhost', secure=True)
    assert other.get('/session', base_url='https://localhost:5443').json == {'admitted': False}


@pytest.mark.parametrize('drift', ['shared-key', 'short-key', 'wrong-connection', 'wrong-checker',
                                   'invalid-event', 'invalid-fingerprint', 'invalid-origin'])
def test_protected_session_config_refuses_unqualified_material(drift):
    from app.access.authentication.protected_review_session import configure_protected_inventory_session

    args = dict(editor_signing_key=b'e' * 32, session_key=b'p' * 32, connection_id=2, checker_id=11,
                request_event_id=19, request_fingerprint='b' * 64, canonical_browser=True)
    name, value = {
        'shared-key': ('session_key', b'e' * 32), 'short-key': ('session_key', b'x' * 31),
        'wrong-connection': ('connection_id', True), 'wrong-checker': ('checker_id', 0),
        'invalid-event': ('request_event_id', 0), 'invalid-fingerprint': ('request_fingerprint', 'invalid'),
        'invalid-origin': ('canonical_browser', 'true'),
    }[drift]
    args[name] = value
    app = Flask('fixture')
    app.secret_key = 'unchanged'
    with pytest.raises(ValueError, match='Protected reviewer session material'):
        configure_protected_inventory_session(app, **args)
    assert app.secret_key == 'unchanged'


@pytest.mark.parametrize('case', ['immutable', 'mutable', 'writable-root', 'legacy-keyring',
                                  'missing-authority', 'mismatched-authority'])
def test_canonical_factory_selects_protected_session_before_extensions(monkeypatch, case):
    """Use the real canonical factory; never initialize runtime DB in this fixture."""
    import os
    from types import SimpleNamespace

    import app as factory
    from app.access.authentication import protected_review_session as protected_session
    from app.infrastructure_automation.kubernetes.inventory_review_confirmation import CanonicalInventoryReviewAuthority
    from app.security import credentials, flask_signing_key

    class FixtureConfig:
        SECRET_KEY_SOURCE = 'protected-file'
        SECRET_KEY = ''
        INTEGRATION_CREDENTIAL_KEY_SOURCE = 'env' if case == 'legacy-keyring' else 'protected-file'
        APP_ENV = 'development'

    class ExtensionsReached(Exception):
        pass

    monkeypatch.setitem(factory.CONFIG_MAP, 'development', FixtureConfig)
    monkeypatch.setenv('KAORI_POSTGRES_DEPLOYMENT_PROFILE', 'bundled')
    monkeypatch.setenv('KAORI_LOCAL_REVIEW_IMMUTABLE', '0' if case == 'mutable' else '1')
    monkeypatch.setenv('KAORI_LOCAL_DEV_RELOAD', '0')
    monkeypatch.setenv('FLASK_DEBUG', '0')
    monkeypatch.setattr(os, 'statvfs', lambda _: SimpleNamespace(
        f_flag=0 if case == 'writable-root' else os.ST_RDONLY,
    ))
    monkeypatch.setattr(flask_signing_key, 'select_startup_signing_key', lambda _: 'editor-only-fixture-key')
    events = []
    monkeypatch.setattr(credentials, 'init_integration_keyring', lambda app: events.append('canonical-keyring'))

    def observe(app):
        assert events == ['canonical-keyring']
        assert app.secret_key != 'editor-only-fixture-key'
        assert app.config['SESSION_COOKIE_NAME'] == COOKIE
        assert app.config['SECRET_KEY_FALLBACKS'] == []
        assert app.extensions['kaori.inventory.canonical_review_authority'] is authority
        raise ExtensionsReached()

    monkeypatch.setattr(factory, '_initialize_extensions', observe)
    context = protected_session.ProtectedInventoryReviewSession(
        session_key=b'p' * 32, connection_id=2, checker_id=11, request_event_id=19, request_fingerprint='b' * 64,
    )
    intent = LocalInventoryStoreIntent(2, 1, 'fixture-cluster', 'kaori-automation', '10.0.0.0/16', '10.1.0.0/16')
    authority = CanonicalInventoryReviewAuthority(
        intent=intent, checker_id=11, request_event_id=20 if case == 'mismatched-authority' else 19,
        request_fingerprint='b' * 64, observe_snapshot=Mock(), deliver_decision=Mock(), confirm_identity=Mock(),
    )
    if case == 'missing-authority':
        authority = None
    if case == 'immutable':
        with pytest.raises(ExtensionsReached):
            factory.create_app('development', _protected_inventory_session=context,
                               _protected_inventory_authority=authority)
    else:
        with pytest.raises(ValueError, match='Immutable canonical Authentication'):
            factory.create_app('development', _protected_inventory_session=context,
                               _protected_inventory_authority=authority)
        assert not events


def test_immutable_canonical_session_disallows_other_mutations_and_wrong_checker(monkeypatch):
    import os
    from types import SimpleNamespace

    from app.access.authentication.protected_review_session import ProtectedInventoryReviewSession

    canonical = Flask('fixture-canonical')
    canonical.config.update(APP_ENV='development', SECRET_KEY='old-editor-fixture', SECRET_KEY_SOURCE='protected-file',
                            INTEGRATION_CREDENTIAL_KEY_SOURCE='protected-file')
    monkeypatch.setenv('KAORI_LOCAL_REVIEW_IMMUTABLE', '1')
    monkeypatch.setenv('KAORI_LOCAL_DEV_RELOAD', '0')
    monkeypatch.setenv('FLASK_DEBUG', '0')
    monkeypatch.setattr(os, 'statvfs', lambda _: SimpleNamespace(f_flag=os.ST_RDONLY))
    context = ProtectedInventoryReviewSession(b'p' * 32, 2, 11, 19, 'b' * 64)
    context.install(canonical)

    def sign_in():
        session.update(_user_id='11:7', auth_source='database', _fresh=True)
        return 'login'

    canonical.add_url_rule('/auth/login', endpoint='auth.login', view_func=sign_in, methods=['POST'])
    canonical.add_url_rule('/review', endpoint='platform_operations.infrastructure_automation_plan.inventory_publication_decision',
                           view_func=lambda: 'review', methods=['POST'])
    canonical.add_url_rule('/publish', endpoint='other.publish', view_func=lambda: 'unsafe', methods=['POST'])
    canonical.add_url_rule('/dashboard', endpoint='other.dashboard', view_func=lambda: 'read', methods=['GET'])
    client = canonical.test_client()
    origin = 'https://localhost:5443'
    assert client.post('/auth/login', base_url=origin).status_code == 200
    review = client.post('/review', base_url=origin)
    assert review.status_code == 200 and 'no-store' in review.headers['Cache-Control']
    assert client.post('/publish', base_url=origin).status_code == 403
    assert client.get('/dashboard', base_url=origin).status_code == 200

    signed = canonical.session_interface.get_signing_serializer(canonical)
    assert signed is not None
    client.set_cookie(COOKIE, signed.dumps(dict(_user_id='8:7', auth_source='database', _fresh=True)),
                      domain='localhost', secure=True)
    assert client.get('/dashboard', base_url=origin).status_code == 403
    assert client.post('/review', base_url=origin).status_code == 403


def test_canonical_confirm_requires_scoped_proof_writer():
    from datetime import UTC, datetime, timedelta
    from unittest.mock import Mock

    from app.access.authentication.action_proof import InventoryDecisionProofBinding
    from app.infrastructure_automation.kubernetes.inventory_review_confirmation import (
        CanonicalInventoryReviewAuthority,
        InventoryReviewSnapshot,
    )
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    intent = LocalInventoryStoreIntent(2, 1, 'fixture-cluster', 'kaori-automation', '10.0.0.0/16', '10.1.0.0/16')
    args = dict(checker_id=11, session_generation=7, request_event_id=19, expected_request='b'*64)
    binding = InventoryDecisionProofBinding(11, 7, 'a'*64)
    expiry = datetime.now(UTC) + timedelta(minutes=3)
    observation = Mock(return_value=(binding, expiry, InventoryReviewSnapshot('c'*64, 1, 2)))
    issuer = Mock(return_value='q'*43)
    deliver = Mock()
    authority = CanonicalInventoryReviewAuthority(
        intent, 11, 19, 'b'*64, observation, deliver, confirm_identity=issuer,
    )
    assert authority.confirm(**args, password='fixture', totp_code='123456') == 'q'*43
    issuer.assert_called_once_with(**args, password='fixture', totp_code='123456',
                                   expected_observation=(binding, expiry))
    deliver.assert_not_called()
