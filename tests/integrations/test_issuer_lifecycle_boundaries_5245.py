"""Service boundaries for consolidated issuer authority; no live provider."""

from datetime import UTC, datetime, timedelta

import pytest
from flask import Flask

from app.access.scope_policy import CredentialIssuerScope
from app.extensions.db import db
from app.secrets_pki import issuer_lifecycle

_SCOPE = CredentialIssuerScope(1, 'openbao', '', 'kv', 'a' * 64)


@pytest.fixture
def sqlite_app():
    app = Flask(__name__)
    app.config.update(SQLALCHEMY_DATABASE_URI='sqlite://', SQLALCHEMY_TRACK_MODIFICATIONS=False)
    db.init_app(app)
    with app.app_context():
        yield
        db.session.remove()


def test_sqlite_issuer_mutation_is_denied(sqlite_app):
    with pytest.raises(issuer_lifecycle.IssuerLifecycleDenied):
        issuer_lifecycle.revoke_issuer_enrollment(actor_id=1, scope=_SCOPE, expected_revision=1)


def test_missing_access_never_calls_native_provider(sqlite_app, monkeypatch):
    def unexpected(*_args, **_kwargs):
        pytest.fail('Provider observation must not be reached without Access.')

    monkeypatch.setattr(issuer_lifecycle, 'observe_transit_issuer', unexpected)
    intent = issuer_lifecycle.IssuerEnrollmentIntent(_SCOPE, 0, datetime.now(UTC) + timedelta(minutes=10))
    with pytest.raises(issuer_lifecycle.IssuerLifecycleDenied):
        issuer_lifecycle.request_issuer_enrollment(actor_id=1, intent=intent, inspection_token='fixture-only')


@pytest.mark.parametrize('digest', ['', 'a' * 63, 'A' * 64])
def test_invalid_challenge_digest_denied_before_provider(sqlite_app, monkeypatch, digest):
    def unexpected(*_args, **_kwargs):
        pytest.fail('Malformed challenge must not reach native provider.')

    monkeypatch.setattr(issuer_lifecycle, 'observe_transit_issuer', unexpected)
    intent = issuer_lifecycle.IssuerApprovalIntent(_SCOPE, digest, 1, 'invalid')
    with pytest.raises(issuer_lifecycle.IssuerLifecycleDenied):
        issuer_lifecycle.approve_issuer_enrollment(actor_id=2, intent=intent, inspection_token='fixture-only')


@pytest.mark.parametrize(
    ('operation', 'failure', 'status'),
    [
        ('enroll', 'disabled', 404),
        ('enroll', 'missing_authority', 404),
        ('enroll', 'expired_session', 303),
        ('enroll', 'http', 403),
        ('enroll', 'wrong_actor', 403),
        ('enroll', 'stale', 409),
        ('approve', 'wrong_challenge', 409),
        ('grant_owner', 'wrong_actor', 403),
        ('grant_approve', 'stale', 409),
        ('grant_cancel', 'stale', 409),
        ('grant_cancel', 'wrong_actor', 403),
        ('grant_cancel', 'expired_session', 303),
        ('grant_cancel', 'http', 403),
        ('revoke', 'wrong_actor', 403),
    ],
)
def test_local_issuer_caller_denies_before_writer(sqlite_app, monkeypatch, operation, failure, status):
    from types import SimpleNamespace

    from flask import current_app
    from werkzeug.exceptions import HTTPException

    from app.secrets_pki import issuer_web

    app = current_app
    app.config.update(SECRET_KEY='fixture-only', WTF_CSRF_ENABLED=False)
    authority = SimpleNamespace(
        scope=_SCOPE,
        source_owner_id=1,
        checker_id=2,
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    actor = SimpleNamespace(id=2 if operation in ('approve', 'revoke') else 1)
    projection = {
        'admin': failure != 'wrong_actor',
        'owner': failure != 'wrong_actor',
        'checker': failure != 'wrong_actor',
        'revoker': failure != 'wrong_actor',
        'grants': [],
        'state': 'draft' if operation in ('approve', 'revoke') else 'not_recorded',
        'revision': 1 if operation in ('approve', 'revoke') else 0,
        'challenge': {'digest': 'b' * 64} if operation == 'approve' else None,
    }
    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: failure != 'disabled')
    monkeypatch.setattr(issuer_web, 'current_user', actor)
    monkeypatch.setattr(
        issuer_web,
        'resolve_deployment_reference',
        lambda *args, **kwargs: None if failure == 'missing_authority' else authority,
    )
    monkeypatch.setattr(issuer_web, 'begin_issuer_transaction', lambda: None)
    monkeypatch.setattr(issuer_web, 'require_local_issuer_preparation', lambda scope: None)
    monkeypatch.setattr(issuer_web, '_projection', lambda *args: projection)
    monkeypatch.setattr(issuer_web, 'login_fresh', lambda: True)
    monkeypatch.setattr(issuer_web, 'has_recent_kaori_admission', lambda *args, **kwargs: failure != 'expired_session')
    monkeypatch.setattr(
        issuer_web, 'issuer_enrollment_confirmation_available', lambda ref: ref == _SCOPE.deployment_ref
    )
    monkeypatch.setattr(
        issuer_web, 'url_for', lambda endpoint, **kw: '/auth/login?confirm_enrollment=' + kw['confirm_enrollment']
    )
    monkeypatch.setattr(issuer_web, 'queue_transient_feedback', lambda **values: None)
    for writer in (
        'request_issuer_grant',
        'approve_issuer_grant',
        'cancel_issuer_grant_draft',
        'request_issuer_enrollment',
        'approve_issuer_enrollment',
        'revoke_issuer_enrollment',
    ):
        monkeypatch.setattr(issuer_web, writer, lambda **kwargs: pytest.fail('Writer reached on denial'))
    data = {
        'deployment_ref': _SCOPE.deployment_ref,
        'operation': operation,
        'revision': '9' if failure == 'stale' else str(projection['revision']),
        'challenge': 'c' * 64,
        'inspection_token': 'fixture-only',
        'signature': 'fixture-only',
    }
    with app.test_request_context(
        '/issuer-preparation',
        method='POST',
        data=data,
        base_url='http://localhost' if failure == 'http' else 'https://localhost',
    ):
        if status == 303:
            response = issuer_web.issuer_preparation_response()
            assert response.status_code == 303
            assert response.location == '/auth/login?confirm_enrollment=' + _SCOPE.deployment_ref
            assert 'fixture-only' not in response.location
        else:
            with pytest.raises(HTTPException) as denial:
                issuer_web.issuer_preparation_response()
            assert denial.value.code == status


@pytest.mark.parametrize(('state', 'revision'), [('not_recorded', 0), ('expired', 2), ('draft', 3)])
def test_local_issuer_owner_delegates_exact_scope_and_session_identity(sqlite_app, monkeypatch, state, revision):
    from types import SimpleNamespace

    from flask import current_app

    from app.secrets_pki import issuer_web

    app = current_app
    app.config.update(SECRET_KEY='fixture-only', WTF_CSRF_ENABLED=False)
    authority = SimpleNamespace(
        scope=_SCOPE,
        source_owner_id=1,
        checker_id=2,
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: True)
    monkeypatch.setattr(issuer_web, 'current_user', SimpleNamespace(id=1))
    monkeypatch.setattr(issuer_web, 'resolve_deployment_reference', lambda *args, **kwargs: authority)
    monkeypatch.setattr(issuer_web, 'begin_issuer_transaction', lambda: None)
    monkeypatch.setattr(issuer_web, 'require_local_issuer_preparation', lambda scope: None)
    monkeypatch.setattr(
        issuer_web,
        '_projection',
        lambda *args: {
            'admin': False,
            'owner': True,
            'checker': False,
            'revoker': False,
            'grants': [],
            'state': state,
            'revision': revision,
            'challenge': None,
            'can_reissue': state == 'draft',
        },
    )
    monkeypatch.setattr(issuer_web, 'login_fresh', lambda: True)
    monkeypatch.setattr(issuer_web, 'has_recent_kaori_admission', lambda *args, **kwargs: True)
    monkeypatch.setattr(issuer_web, 'url_for', lambda *args, **kwargs: '/review')
    calls = []
    monkeypatch.setattr(issuer_web, 'request_issuer_enrollment', lambda **kwargs: calls.append(kwargs))
    data = {
        'deployment_ref': _SCOPE.deployment_ref,
        'operation': 'enroll',
        'revision': str(revision),
        'inspection_token': 'fixture-only',
        'actor_id': '999',
        'provider_namespace': 'untrusted',
        'mount': 'untrusted',
    }
    with app.test_request_context('/issuer-preparation', method='POST', data=data, base_url='https://localhost'):
        response = issuer_web.issuer_preparation_response()
    assert response.status_code == 302
    assert response.headers['Cache-Control'] == 'no-store'
    assert calls == [
        {
            'actor_id': 1,
            'intent': issuer_lifecycle.IssuerEnrollmentIntent(_SCOPE, revision, authority.expires_at),
            'inspection_token': 'fixture-only',
            'local_preparation': True,
        }
    ]
    assert 'fixture-only' not in response.get_data(as_text=True)


@pytest.mark.parametrize('receipt_current', [True, False])
def test_denied_enrollment_preserves_authorized_view(sqlite_app, monkeypatch, receipt_current):
    from types import SimpleNamespace

    from flask import current_app
    from werkzeug.exceptions import Conflict

    from app.secrets_pki import issuer_web

    app = current_app
    app.config.update(SECRET_KEY='fixture-only', WTF_CSRF_ENABLED=False)
    authority = SimpleNamespace(
        scope=_SCOPE,
        source_owner_id=1,
        checker_id=2,
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    initial = {
        'admin': False,
        'owner': True,
        'checker': False,
        'revoker': False,
        'grants': [],
        'state': 'not_recorded',
        'revision': 0,
        'challenge': None,
    }
    refreshed = {**initial, 'state': 'draft', 'revision': 1}
    receipts = iter([authority, authority if receipt_current else None])
    projections = iter([initial, refreshed])

    def denied(**kwargs):
        raise issuer_lifecycle.IssuerLifecycleDenied('fixture denial')

    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: True)
    monkeypatch.setattr(issuer_web, 'current_user', SimpleNamespace(id=1))
    monkeypatch.setattr(issuer_web, 'resolve_deployment_reference', lambda *args, **kwargs: next(receipts))
    monkeypatch.setattr(issuer_web, 'begin_issuer_transaction', lambda: None)
    monkeypatch.setattr(issuer_web, 'require_local_issuer_preparation', lambda scope: None)
    monkeypatch.setattr(issuer_web, '_projection', lambda *args: next(projections))
    monkeypatch.setattr(issuer_web, 'login_fresh', lambda: True)
    monkeypatch.setattr(issuer_web, 'has_recent_kaori_admission', lambda *args, **kwargs: True)
    monkeypatch.setattr(issuer_web, 'request_issuer_enrollment', denied)
    monkeypatch.setattr(issuer_web, '_page', lambda **values: values)
    data = {
        'deployment_ref': _SCOPE.deployment_ref,
        'operation': 'enroll',
        'revision': '0',
        'inspection_token': 'fixture-only',
    }
    with app.test_request_context('/issuer-preparation', method='POST', data=data, base_url='https://localhost'):
        if not receipt_current:
            with pytest.raises(Conflict):
                issuer_web.issuer_preparation_response()
        else:
            response, status = issuer_web.issuer_preparation_response()
            assert status == 409
            assert response['projection'] == refreshed
            assert response['deployment_ref'] == _SCOPE.deployment_ref
            assert 'Issuer action denied' in response['message']
            assert 'fixture-only' not in str(response)


@pytest.mark.parametrize(
    ('actor_id', 'permissions', 'workflow', 'reference', 'receipt', 'expected'),
    [
        (1, {'secrets_pki.view', 'secrets_pki.request_credential_issuer'}, True, _SCOPE.deployment_ref, True, True),
        (2, {'secrets_pki.view', 'secrets_pki.approve_credential_issuer'}, True, _SCOPE.deployment_ref, True, True),
        (2, {'secrets_pki.view', 'roles.manage', 'users.manage'}, True, _SCOPE.deployment_ref, True, True),
        (2, {'secrets_pki.view'}, True, _SCOPE.deployment_ref, True, False),
        (2, {'secrets_pki.view', 'secrets_pki.request_credential_issuer'}, True, _SCOPE.deployment_ref, True, False),
        (1, {'secrets_pki.view', 'secrets_pki.request_credential_issuer'}, False, _SCOPE.deployment_ref, True, False),
        (1, {'secrets_pki.view', 'secrets_pki.request_credential_issuer'}, True, 'b' * 64, True, False),
        (1, {'secrets_pki.view', 'secrets_pki.request_credential_issuer'}, True, _SCOPE.deployment_ref, False, False),
    ],
)
def test_issuer_enrollment_entry_requires_exact_local_scope(
    monkeypatch, actor_id, permissions, workflow, reference, receipt, expected
):
    from types import SimpleNamespace

    from app.secrets_pki import issuer_web

    role = SimpleNamespace(is_active=True, permission_keys=lambda: permissions)
    actor = SimpleNamespace(id=actor_id, is_active=True, is_super_admin=True, role_record=role)
    authority = SimpleNamespace(source_owner_id=1, checker_id=2) if receipt else None
    monkeypatch.setattr(issuer_web, 'current_user', actor)
    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: workflow)
    monkeypatch.setattr(issuer_web, '_configured_deployment_reference', lambda: reference)
    monkeypatch.setattr(issuer_web, 'resolve_deployment_authority', lambda *args, **kwargs: authority)
    assert issuer_web.issuer_enrollment_entry_available(_SCOPE) is expected


def test_local_issuer_caller_missing_csrf_denied_before_authority(sqlite_app, monkeypatch):
    from types import SimpleNamespace

    from flask import current_app
    from werkzeug.exceptions import HTTPException

    from app.secrets_pki import issuer_web

    current_app.config.update(SECRET_KEY='fixture-only', WTF_CSRF_ENABLED=True)
    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: True)
    monkeypatch.setattr(issuer_web, 'current_user', SimpleNamespace(id=1))
    monkeypatch.setattr(
        issuer_web, 'resolve_deployment_reference', lambda *args, **kwargs: pytest.fail('Authority reached')
    )
    with current_app.test_request_context(
        '/issuer-preparation', method='POST', data={'operation': 'grant_owner', 'deployment_ref': 'a' * 64}
    ):
        with pytest.raises(HTTPException) as denial:
            issuer_web.issuer_preparation_response()
        assert denial.value.code == 400


@pytest.mark.parametrize('present', (True, False))
def test_local_issuer_get_auto_selects_configured_deployment_without_pasting_ref(sqlite_app, monkeypatch, present):
    from types import SimpleNamespace

    from flask import current_app

    from app.secrets_pki import issuer_web

    reference = 'a' * 64
    authority = SimpleNamespace(scope=SimpleNamespace(deployment_ref=reference))
    calls = []

    def resolve(ref, **kwargs):
        calls.append(ref)
        return authority if present else None

    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: True)
    monkeypatch.setattr(issuer_web, 'current_user', SimpleNamespace(id=7))
    monkeypatch.setattr(issuer_web, '_configured_deployment_reference', lambda: reference, raising=False)
    monkeypatch.setattr(issuer_web, 'resolve_deployment_reference', resolve)
    monkeypatch.setattr(issuer_web, 'begin_issuer_transaction', lambda: None)
    monkeypatch.setattr(issuer_web, 'require_local_issuer_preparation', lambda scope: None)
    monkeypatch.setattr(issuer_web, '_projection', lambda *_: {'state': 'not_recorded'})
    monkeypatch.setattr(issuer_web, '_page', lambda **values: values)
    monkeypatch.setitem(current_app.config, 'WTF_CSRF_ENABLED', False)
    with current_app.test_request_context('/issuer-preparation'):
        response = issuer_web.issuer_preparation_response()
    assert calls == [reference]
    if present:
        assert response['projection']['state'] == 'not_recorded'
        assert response['deployment_ref'] == reference
    else:
        assert 'signed deployment receipt' in response['message']
        assert 'projection' not in response
        assert response['deployment_ref'] == reference


def test_configured_issuer_identity_is_derived_only_from_explicit_local_scope(sqlite_app, monkeypatch):
    from types import SimpleNamespace

    from app.secrets_pki import issuer_setup_scope, issuer_web

    monkeypatch.delenv('KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID', raising=False)
    assert issuer_web._configured_deployment_reference() is None
    monkeypatch.setenv('KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID', '2')
    monkeypatch.setenv('KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT', 'pilot-kv')
    monkeypatch.setenv('KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT', 'development')
    identity = SimpleNamespace(id=2, environment='development')
    monkeypatch.setattr(issuer_web.db.session, 'get', lambda *_: identity)
    local = SimpleNamespace(ownership='external', endpoint='https://secret-store:8200', cluster_id='fixture')
    monkeypatch.setattr(issuer_setup_scope, 'current_local_inventory_source', lambda *a, **kw: local, raising=False)
    assert issuer_web._configured_deployment_reference() is None
    local.ownership = 'internal'
    assert len(issuer_web._configured_deployment_reference()) == 64


@pytest.mark.parametrize('reference', ('', 'a' * 64))
def test_issuer_setup_explains_file_custody_without_accepting_uploads(reference):
    from pathlib import Path

    from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

    templates = Path(__file__).resolve().parents[2] / 'app' / 'templates'
    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(templates),
            ]
        ),
        autoescape=True,
    )
    env.globals['url_for'] = lambda endpoint, **kwargs: '/' + endpoint
    env.filters['environment_name'] = lambda value, **_kwargs: value
    html = env.get_template('secrets_pki/issuer_preparation.html').render(
        projection=None, deployment_ref=reference, message='Receipt missing.', can_download_setup=bool(reference)
    )
    assert ('Download Setup Request' in html) == bool(reference)
    assert 'Key &amp; Evidence Custody' in html
    assert 'root.pub</code>' in html
    assert ('deployment-' + (reference or '&lt;deployment_ref&gt;') + '.json') in html
    assert 'custody-&lt;challenge_sha256&gt;.json' in html
    assert 'Never upload private keys' in html
    assert 'type="file"' not in html


def test_production_rehearsal_cannot_reuse_development_issuer_controls(monkeypatch):
    from types import SimpleNamespace

    from werkzeug.exceptions import NotFound

    from app.infrastructure_automation.remote_job_review import review_enabled
    from app.secrets_pki import issuer_web

    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    monkeypatch.setenv('KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW', '1')
    monkeypatch.setattr(issuer_web, 'current_user', SimpleNamespace(has_permission=lambda _key: True))
    app = Flask(__name__)
    app.config['APP_ENV'] = 'production'
    with app.test_request_context('/issuer-preparation', base_url='https://localhost'):
        assert not review_enabled()
        with pytest.raises(NotFound):
            issuer_web.issuer_preparation_response()


def test_local_issuer_setup_request_is_downloadable_without_a_receipt(sqlite_app, monkeypatch):
    from types import SimpleNamespace

    from flask import current_app

    from app.secrets_pki import issuer_web

    app = current_app
    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: True)
    monkeypatch.setattr(issuer_web, 'current_user', SimpleNamespace(id=7, has_permission=lambda key: True))
    monkeypatch.setattr(
        issuer_web,
        '_configured_deployment',
        lambda: (_SCOPE, 'https://secret-store:8200', 'fixture-cluster'),
        raising=False,
    )

    def unexpected(*args, **kwargs):
        pytest.fail('A setup request must not reach verification or enrollment.')

    monkeypatch.setattr(issuer_web, 'resolve_deployment_reference', unexpected)
    monkeypatch.setattr(issuer_web, 'begin_issuer_transaction', unexpected)
    with app.test_request_context('/issuer-preparation?download=setup-request'):
        response = issuer_web.issuer_preparation_response()
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert (
        response.headers['Content-Disposition']
        == f'attachment; filename="issuer-setup-request-{_SCOPE.deployment_ref}.json"'
    )
    value = response.get_json()
    assert value['schema'] == 'kaori.secrets.issuer_setup_request.v1'
    assert value['state'] == 'unsigned'
    assert value['scope']['deployment_ref'] == _SCOPE.deployment_ref
    assert value['provider']['endpoint'] == 'https://secret-store:8200'
    assert 'signature' not in value and 'source_owner_id' not in value and 'checker_id' not in value


@pytest.mark.parametrize(
    ('query', 'available', 'admin', 'configured', 'status'),
    [
        ('download=setup-request', False, True, True, 404),
        ('download=setup-request', True, False, True, 404),
        ('download=setup-request', True, True, False, 409),
        ('download=setup-request&deployment_ref=foreign', True, True, True, 400),
        ('download=setup-request&download=setup-request', True, True, True, 400),
    ],
)
def test_setup_request_rejects_unqualified_download(
    sqlite_app, monkeypatch, query, available, admin, configured, status
):
    from types import SimpleNamespace

    from flask import current_app
    from werkzeug.exceptions import HTTPException

    from app.secrets_pki import issuer_web

    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: available)
    monkeypatch.setattr(issuer_web, 'current_user', SimpleNamespace(id=7, has_permission=lambda key: admin))
    monkeypatch.setattr(
        issuer_web,
        '_configured_deployment',
        lambda: (_SCOPE, 'https://secret-store:8200', 'fixture-cluster') if configured else None,
        raising=False,
    )
    with current_app.test_request_context('/issuer-preparation?' + query):
        with pytest.raises(HTTPException) as error:
            issuer_web.issuer_preparation_response()
    assert error.value.code == status


@pytest.mark.parametrize(
    ('method', 'environment', 'native', 'status'),
    [
        ('GET', 'development', '1', 200),
        ('POST', 'development', '1', 404),
        ('GET', 'production', '1', 404),
        ('GET', 'development', '0', 404),
    ],
)
def test_running_native_f5_can_download_unsigned_request_only(
    sqlite_app,
    monkeypatch,
    method,
    environment,
    native,
    status,
):
    from types import SimpleNamespace

    from flask import current_app
    from werkzeug.exceptions import HTTPException

    from app.secrets_pki import issuer_web

    monkeypatch.setenv('APP_ENV', environment)
    monkeypatch.setenv('KAORI_DEV_VSCODE_NATIVE', native)
    monkeypatch.setitem(current_app.config, 'APP_ENV', environment)
    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: False)
    monkeypatch.setattr(issuer_web, 'current_user', SimpleNamespace(id=7, has_permission=lambda key: True))
    monkeypatch.setattr(
        issuer_web, '_native_setup_deployment', lambda: (_SCOPE, 'https://secret-store:8200', 'fixture'), raising=False
    )

    def unexpected(*args, **kwargs):
        pytest.fail('Native export-only profile must not reach enrollment.')

    monkeypatch.setattr(issuer_web, 'resolve_deployment_reference', unexpected)
    with current_app.test_request_context('/issuer-preparation?download=setup-request', method=method):
        if status == 200:
            response = issuer_web.issuer_preparation_response()
            assert response.status_code == 200 and response.get_json()['state'] == 'unsigned'
        else:
            with pytest.raises(HTTPException) as error:
                issuer_web.issuer_preparation_response()
            assert error.value.code == status


@pytest.mark.parametrize(
    ('query', 'entry', 'expected'),
    [
        ('', {'can_download': True, 'receipt_verified': True}, 200),
        ('', {'can_download': True, 'receipt_verified': False}, 200),
        ('', {'can_download': False, 'receipt_verified': False}, 404),
        ('', None, 404),
        ('?deployment_ref=other', {'can_download': True, 'receipt_verified': True}, 400),
    ],
)
def test_issuer_receipt_check_reloads_only_the_configured_deployment(sqlite_app, monkeypatch, query, entry, expected):
    from pathlib import Path

    from flask import current_app
    from jinja2 import FileSystemLoader
    from werkzeug.exceptions import HTTPException

    from app.secrets_pki import issuer_web

    monkeypatch.setattr(issuer_web, 'issuer_setup_entry', lambda: entry)
    current_app.jinja_loader = FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates')
    with current_app.test_request_context('/issuer-receipt-status' + query):
        if expected != 200:
            with pytest.raises(HTTPException) as error:
                issuer_web.issuer_receipt_status_response()
            assert error.value.code == expected
            return
        response = issuer_web.issuer_receipt_status_response()
        assert response.status_code == 200
        assert response.headers['Cache-Control'] == 'no-store'
        text = response.get_data(as_text=True)
        assert ('Signed deployment receipt verified' in text) is entry['receipt_verified']
        assert ('Waiting for signed deployment receipt' in text) is not entry['receipt_verified']


@pytest.mark.parametrize(
    'operation', ('grant_owner', 'grant_checker', 'grant_revoker', 'grant_approve', 'grant_cancel')
)
@pytest.mark.parametrize('denied', (False, True))
def test_issuer_grant_feedback_only_reports_committed_outcome(sqlite_app, monkeypatch, operation, denied):
    from types import SimpleNamespace

    from flask import current_app

    from app.secrets_pki import issuer_web

    app = current_app
    app.config.update(SECRET_KEY='fixture-only', WTF_CSRF_ENABLED=False)
    authority = SimpleNamespace(
        scope=_SCOPE,
        source_owner_id=1,
        checker_id=2,
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    policy_id = 'a' * 36
    projection = {
        'admin': True,
        'owner': True,
        'checker': False,
        'revoker': False,
        'grants': [
            {
                'id': policy_id,
                'revision': 1,
                'approve': operation != 'grant_cancel',
                'cancel': operation == 'grant_cancel',
            }
        ],
        'state': 'not_recorded',
        'revision': 0,
        'challenge': None,
    }
    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: True)
    monkeypatch.setattr(issuer_web, 'current_user', SimpleNamespace(id=1))
    monkeypatch.setattr(issuer_web, 'resolve_deployment_reference', lambda *args, **kwargs: authority)
    monkeypatch.setattr(issuer_web, '_current_projection', lambda *args: projection)
    monkeypatch.setattr(issuer_web, 'login_fresh', lambda: True)
    monkeypatch.setattr(issuer_web, 'has_recent_kaori_admission', lambda *args, **kwargs: True)
    monkeypatch.setattr(issuer_web, 'url_for', lambda *args, **kwargs: '/review')
    monkeypatch.setattr(issuer_web, '_page', lambda **values: values)
    feedback = []
    monkeypatch.setattr(issuer_web, 'queue_transient_feedback', lambda **kw: feedback.append(kw), raising=False)
    calls = []

    def writer(**kwargs):
        calls.append(kwargs)
        if denied:
            raise issuer_web.ScopedGrantRejected('fixture denial')

    monkeypatch.setattr(issuer_web, 'request_issuer_grant', writer)
    monkeypatch.setattr(issuer_web, 'approve_issuer_grant', writer)
    if operation == 'grant_cancel':
        monkeypatch.setattr(issuer_web, 'cancel_issuer_grant_draft', writer)
    data = {'deployment_ref': _SCOPE.deployment_ref, 'operation': operation, 'policy_id': policy_id, 'revision': '1'}
    with app.test_request_context('/issuer-preparation', method='POST', data=data, base_url='https://localhost'):
        response = issuer_web.issuer_preparation_response()
        assert (response[1] if denied else response.status_code) == (409 if denied else 302)
    assert len(calls) == 1
    if operation == 'grant_cancel':
        assert calls[0] == {'actor_user_id': 1, 'policy_id': policy_id, 'expected_revision': 1, 'scope': _SCOPE}
    assert len(feedback) == 1
    assert feedback[0]['status'] == ('warning' if denied else 'success')
    assert 'fixture denial' not in str(feedback)


@pytest.mark.parametrize(
    ('state', 'start_delta', 'end_delta', 'expected', 'blocks'),
    [
        ('active', -1, 1, 'active', True),
        ('draft', -1, 1, 'draft', True),
        ('active', -2, -1, 'expired', False),
        ('draft', -2, -1, 'expired', False),
        ('active', 1, 2, 'scheduled', True),
        ('revoked', -1, 1, 'revoked', False),
    ],
)
def test_issuer_grant_display_distinguishes_effective_and_repeatable(state, start_delta, end_delta, expected, blocks):
    from app.secrets_pki.issuer_web import _grant_display_state

    now = datetime.now(UTC)
    assert _grant_display_state(
        state, now + timedelta(minutes=start_delta), now + timedelta(minutes=end_delta), now
    ) == (expected, blocks)


def test_reauthentication_uses_only_current_configured_enrollment_scope(sqlite_app, monkeypatch):
    from app.secrets_pki import issuer_web

    monkeypatch.setattr(issuer_web, '_configured_deployment', lambda: (_SCOPE, 'https://fixture', 'fixture'))
    calls = []
    monkeypatch.setattr(issuer_web, 'issuer_enrollment_entry_available', lambda scope: calls.append(scope) or True)
    assert not issuer_web.issuer_enrollment_confirmation_available('b' * 64)
    assert not calls
    assert issuer_web.issuer_enrollment_confirmation_available(_SCOPE.deployment_ref)
    assert calls == [_SCOPE]
    monkeypatch.setattr(issuer_web, 'issuer_enrollment_entry_available', lambda scope: False)
    assert not issuer_web.issuer_enrollment_confirmation_available(_SCOPE.deployment_ref)


@pytest.mark.parametrize(
    'operation,fault',
    [
        ('enroll', None),
        ('approve', None),
        ('enroll', 'supplied-token'),
        ('approve', 'supplied-signature'),
        ('approve', 'waiting'),
        ('enroll', 'controller-unavailable'),
    ],
)
def test_managed_issuer_post_accepts_only_user_decision_not_credentials(sqlite_app, monkeypatch, operation, fault):
    from types import SimpleNamespace

    from flask import current_app
    from werkzeug.exceptions import HTTPException

    from app.secrets_pki import issuer_web

    app = current_app
    app.config.update(SECRET_KEY='fixture-only', WTF_CSRF_ENABLED=False)
    authority = SimpleNamespace(
        scope=_SCOPE, source_owner_id=1, checker_id=2, expires_at=datetime.now(UTC) + timedelta(minutes=10)
    )
    is_approval = operation == 'approve'
    projection = {
        'managed_workflow': True,
        'managed_controller_state': 'unavailable' if fault == 'controller-unavailable' else 'idle',
        'admin': False,
        'owner': not is_approval,
        'checker': is_approval,
        'revoker': False,
        'grants': [],
        'state': 'draft' if is_approval else 'expired',
        'revision': 1,
        'challenge': {'digest': 'b' * 64, 'proof_delivered': fault != 'waiting'} if is_approval else None,
    }
    monkeypatch.setattr(issuer_web, 'local_issuer_workflow_available', lambda: True)
    monkeypatch.setattr(issuer_web, 'current_user', SimpleNamespace(id=2 if is_approval else 1))
    monkeypatch.setattr(issuer_web, 'resolve_deployment_reference', lambda *a, **k: authority)
    monkeypatch.setattr(issuer_web, '_current_projection', lambda *a: projection)
    monkeypatch.setattr(issuer_web, 'login_fresh', lambda: True)
    monkeypatch.setattr(issuer_web, 'has_recent_kaori_admission', lambda *a, **k: True)
    monkeypatch.setattr(issuer_web, 'url_for', lambda *a, **k: '/review')
    monkeypatch.setattr(issuer_web, '_page', lambda **kwargs: kwargs['message'])
    calls = []
    monkeypatch.setattr(issuer_web, 'request_issuer_enrollment', lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(issuer_web, 'approve_issuer_enrollment', lambda **kwargs: calls.append(kwargs))
    data = {'deployment_ref': _SCOPE.deployment_ref, 'operation': operation, 'revision': '1'}
    if is_approval:
        data['challenge'] = 'b' * 64
    if fault == 'supplied-token':
        data['inspection_token'] = 'fixture-only'
    if fault == 'supplied-signature':
        data['signature'] = 'fixture-only'
    with app.test_request_context('/issuer-preparation', method='POST', data=data, base_url='https://localhost'):
        if fault == 'waiting':
            response, status = issuer_web.issuer_preparation_response()
            assert status == 409 and 'Evidence is not ready' in response
            assert not calls
        elif fault == 'controller-unavailable':
            response, status = issuer_web.issuer_preparation_response()
            assert status == 409 and 'Automatic evidence preparation is unavailable' in response
            assert not calls
        elif fault:
            with pytest.raises(HTTPException) as error:
                issuer_web.issuer_preparation_response()
            assert error.value.code == 400
            assert not calls
        else:
            assert issuer_web.issuer_preparation_response().status_code == 302
            assert calls[0]['inspection_token'] == '' and calls[0]['use_managed_inspection'] is True
            assert calls[0]['actor_id'] == (2 if is_approval else 1)
            if is_approval:
                assert calls[0]['use_delivered_possession'] is True and calls[0]['intent'].signature == ''
