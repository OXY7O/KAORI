"""Real PostgreSQL transaction tests for inventory review; this does not implement Authentication."""

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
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
from app.models.authentication_action_proof import AuthenticationActionProof
from app.models.authentication_security import AuthenticationSecurityPolicy
from app.models.identity import ExternalIdentityLink, IdentityProvider
from app.models.notification import Notification
from app.models.rbac import Permission, Role, RolePermission
from app.models.user import User
from app.platform_operations.notifications.actors import system_actor_snapshot

_DSN = 'postgresql://postgres:postgres@127.0.0.1:55432/kaori_test'
_REF = InventoryStoreReference(1, 'openbao', '12345678-1234-4234-8234-123456789abc', 'kaori-automation', 3, 'a' * 64)
_INTENT = LocalInventoryStoreIntent(3, 1, '12345678-1234-4234-8234-123456789abc', 'kaori-automation', '10.0.0.0/16', '10.1.0.0/16')


@pytest.fixture
def review_store(monkeypatch, request):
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
        reference = getattr(request, 'param', _REF)
        monkeypatch.setattr(service, 'reference_for_inventory_review', lambda _: reference)
        # The review-only fixture has no provider/receipt tables.
        monkeypatch.setattr(service, '_snapshot_already_verified', lambda *_: False)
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
                    tables=[
                        Role.__table__, Permission.__table__, RolePermission.__table__,
                        User.__table__, AuditEvent.__table__, Notification.__table__,
                        AuthenticationActionProof.__table__, AuthenticationSecurityPolicy.__table__,
                        IdentityProvider.__table__, ExternalIdentityLink.__table__,
                    ],
                )
                now = datetime.now(UTC)
                db.session.add_all([
                    User(
                        id=1, username='checker-fixture', email='checker@test.invalid', is_super_admin=True,
                        auth_source='database', auth_session_version=8,
                        auth_session_issued_at=now, auth_session_activity_at=now,
                    ),
                    User(id=2, username='maker-fixture', email='maker@test.invalid'),
                ])
                # Marker only: models a caller write, not an Authentication proof or schema.
                db.session.execute(text('CREATE TABLE qa_caller_marker (id integer PRIMARY KEY, consumed boolean NOT NULL)'))
                db.session.execute(text('INSERT INTO qa_caller_marker VALUES (1, false)'))
                db.session.commit()
                pending = service.record_inventory_review_request(_INTENT, actor_id=2, expected_snapshot=reference.fingerprint)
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


def test_real_proof_and_inventory_decision_rollback_and_replay(review_store):
    from app.access.authentication import action_proof

    _, expected_request, request_id = review_store
    now = datetime.now(UTC)
    binding = action_proof.InventoryDecisionProofBinding(1, 8, _REF.fingerprint)
    with db.session.begin():
        token = action_proof.stage_verified_inventory_decision_proof(
            binding, now=now, action_expires_at=now + timedelta(minutes=1),
        )
    service.begin_security_review_transaction()
    action_proof.stage_consume_inventory_decision_proof(binding, token, now=now)
    service._stage_inventory_review_decision(
        _INTENT, actor_id=1, expected_request=expected_request, expected_request_event_id=request_id,
    )
    db.session.rollback()
    assert AuthenticationActionProof.query.one().consumed_at is None
    assert AuditEvent.query.count() == Notification.query.count() == 1
    db.session.rollback()
    service.begin_security_review_transaction()
    action_proof.stage_consume_inventory_decision_proof(binding, token, now=now)
    service._stage_inventory_review_decision(
        _INTENT, actor_id=1, expected_request=expected_request, expected_request_event_id=request_id,
    )
    db.session.commit()
    assert AuthenticationActionProof.query.one().consumed_at is not None
    assert AuditEvent.query.count() == Notification.query.count() == 2
    db.session.rollback()
    service.begin_security_review_transaction()
    with pytest.raises(action_proof.ActionProofDenied):
        action_proof.stage_consume_inventory_decision_proof(binding, token, now=now)
    db.session.rollback()
    assert AuditEvent.query.count() == Notification.query.count() == 2


@pytest.mark.parametrize('case', ['wrong_intent', 'wrong_generation', 'expired', 'cancelled'])
def test_real_proof_denies_changed_expired_and_cancelled_actions(review_store, case):
    from app.access.authentication import action_proof

    now = datetime.now(UTC)
    binding = action_proof.InventoryDecisionProofBinding(1, 8, _REF.fingerprint)
    with db.session.begin():
        token = action_proof.stage_verified_inventory_decision_proof(
            binding, now=now, action_expires_at=now + timedelta(minutes=1),
        )
    if case == 'cancelled':
        with db.session.begin():
            action_proof.stage_cancel_inventory_decision_proof(binding, token, now=now)
    if case == 'wrong_intent':
        binding = action_proof.InventoryDecisionProofBinding(1, 8, 'b' * 64)
    if case == 'wrong_generation':
        binding = action_proof.InventoryDecisionProofBinding(1, 9, _REF.fingerprint)
    if case == 'expired':
        now += timedelta(minutes=1)
    with pytest.raises(action_proof.ActionProofDenied), db.session.begin():
        action_proof.stage_consume_inventory_decision_proof(binding, token, now=now)
    assert AuthenticationActionProof.query.one().consumed_at is None
    assert AuditEvent.query.count() == Notification.query.count() == 1

def test_protected_approval_binds_exact_request_and_rolls_back_before_success(review_store, monkeypatch):
    from app.access.authentication import action_proof
    from app.infrastructure_automation.kubernetes import inventory_review_confirmation as confirmation

    _, expected_request, request_id = review_store
    monkeypatch.setattr(service, '_read_actor', service._current_actor)
    params = {
        'checker_id': 1,
        'session_generation': 8,
        'request_event_id': request_id,
        'expected_request': expected_request,
    }
    with db.session.begin():
        binding, expires = confirmation.inventory_approval_proof_binding(_INTENT, **params)
        token = action_proof.stage_verified_inventory_decision_proof(
            binding, now=datetime.now(UTC), action_expires_at=expires,
        )
    with pytest.raises(service.InventoryPublicationReviewDenied):
        confirmation.commit_inventory_approval_with_proof(
            _INTENT, proof_handle=token, **{**params, 'request_event_id': request_id + 1},
        )
    def fail_notice(*args, **kwargs):
        raise RuntimeError('fixture notification failure')

    with monkeypatch.context() as patch:
        patch.setattr(service, '_notify_inventory_review', fail_notice)
        with pytest.raises(RuntimeError, match='fixture notification failure'):
            confirmation.commit_inventory_approval_with_proof(_INTENT, proof_handle=token, **params)
    assert AuthenticationActionProof.query.one().consumed_at is None
    assert AuditEvent.query.count() == Notification.query.count() == 1
    db.session.rollback()
    result = confirmation.commit_inventory_approval_with_proof(_INTENT, proof_handle=token, **params)
    assert result['request_event_id'] == request_id
    assert result['publication_authorized'] is False
    assert AuthenticationActionProof.query.one().consumed_at is not None
    assert AuditEvent.query.count() == Notification.query.count() == 2

def test_confirm_identity_does_not_approve_and_denies_throttled_checker(review_store, monkeypatch):
    from app.access.authentication import action_proof
    from app.infrastructure_automation.kubernetes import inventory_review_confirmation as confirmation

    _, expected_request, request_id = review_store
    monkeypatch.setattr(service, '_read_actor', service._current_actor)
    calls = []
    monkeypatch.setattr(
        confirmation, 'require_personal_factor_assurance',
        lambda user, value, **kw: calls.append((user.id, 'password', value, kw['strict_primary'])),
        raising=False,
    )
    monkeypatch.setattr(
        confirmation, 'stage_admin_totp_assurance',
        lambda user, value: calls.append((user.id, 'totp', value)),
        raising=False,
    )
    monkeypatch.setattr(confirmation, 'shared_identity_budget', lambda _: True, raising=False)
    params = {
        'checker_id': 1, 'session_generation': 8, 'request_event_id': request_id,
        'expected_request': expected_request,
    }
    with pytest.raises(action_proof.ActionProofDenied):
        confirmation.confirm_inventory_approval_identity(
            _INTENT, password='synthetic-password', totp_code='synthetic-totp', **params,
        )
    assert calls == []
    assert AuthenticationActionProof.query.count() == 0
    db.session.rollback()
    monkeypatch.setattr(confirmation, 'shared_identity_budget', lambda _: False, raising=False)
    token = confirmation.confirm_inventory_approval_identity(
        _INTENT, password='synthetic-password', totp_code='synthetic-totp', **params,
    )
    assert calls == [(1, 'password', 'synthetic-password', True), (1, 'totp', 'synthetic-totp')]
    assert AuthenticationActionProof.query.one().consumed_at is None
    assert AuditEvent.query.count() == Notification.query.count() == 1
    assert db.session.get(User, 1).auth_session_version == 8
    db.session.rollback()
    result = confirmation.commit_inventory_approval_with_proof(_INTENT, proof_handle=token, **params)
    assert result['publication_authorized'] is False
    assert AuthenticationActionProof.query.one().consumed_at is not None
    assert AuditEvent.query.count() == Notification.query.count() == 2


@contextmanager
def _scoped_reviewer_login_app(owner_app, *, with_login):
    """Disposable login only; use real PostgreSQL grants, not an owner or SET ROLE."""
    import secrets

    from psycopg2 import sql
    from sqlalchemy.engine import make_url

    from scripts.devcontainer.inventory_reviewer_locks import install_reviewer_lock_boundary

    role = 'kaori_inventory_reviewer'
    password = secrets.token_urlsafe(24)
    owner_engine = db.engine
    assert owner_engine.url == make_url(_DSN)
    with owner_engine.begin() as connection:
        schema = connection.scalar(text('SELECT current_schema()'))
        assert isinstance(schema, str) and schema.startswith('qa_review_5257_')
        assert connection.scalar(text("SELECT current_database() = 'kaori_test'"))
        cursor = connection.connection.cursor()
        role_id = sql.Identifier(role)
        schema_id = sql.Identifier(schema)
        cursor.execute(sql.SQL('CREATE ROLE {} LOGIN NOINHERIT PASSWORD %s').format(role_id), (password,))
        cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(schema_id, role_id))
        allowed = (
            User, Role, Permission, RolePermission, AuditEvent, Notification, AuthenticationActionProof,
            AuthenticationSecurityPolicy, IdentityProvider, ExternalIdentityLink,
        )
        from app.models.authentication_security import AuthenticationMfaFactor

        for relation in (*allowed, AuthenticationMfaFactor):
            cursor.execute(sql.SQL('GRANT SELECT ON TABLE {}.{} TO {}').format(
                schema_id, sql.Identifier(relation.__tablename__), role_id,
            ))

        writers = {
            AuthenticationMfaFactor.__tablename__: ('last_accepted_step', 'updated_at'),
            AuthenticationActionProof.__tablename__: ('consumed_at',),
        }
        if with_login:
            writers[User.__tablename__] = (
                'auth_session_version', 'auth_session_issued_at', 'auth_session_activity_at', 'last_login_at',
                'last_login_ip', 'last_auth_source', 'updated_at',
            )
        for relation, cols in writers.items():
            cursor.execute(sql.SQL('GRANT UPDATE ({}) ON TABLE {}.{} TO {}').format(
                sql.SQL(', ').join(map(sql.Identifier, cols)), schema_id, sql.Identifier(relation), role_id,
            ))
        for relation in (AuditEvent, Notification, AuthenticationActionProof):
            tablename = relation.__tablename__
            cursor.execute(sql.SQL('GRANT INSERT ON TABLE {}.{} TO {}').format(
                schema_id, sql.Identifier(tablename), role_id,
            ))
            if 'id' not in relation.__table__.columns:
                continue
            seq = connection.scalar(text('SELECT pg_get_serial_sequence(:rel, :col)'),
                                    {'rel': f'{schema}.{tablename}', 'col': 'id'})
            if seq:
                seq_schema, seq_name = seq.split('.')
                cursor.execute(sql.SQL('GRANT USAGE ON SEQUENCE {}.{} TO {}').format(
                    sql.Identifier(seq_schema), sql.Identifier(seq_name), role_id,
                ))
        install_reviewer_lock_boundary(cursor, connection_id=_INTENT.connection_id, schema=schema)
        cursor.close()
        assert connection.scalar(text('''
            SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            CROSS JOIN LATERAL aclexplode(p.proacl) a
            WHERE n.nspname = :schema AND p.proname LIKE 'kaori_reviewer_lock_%'
            AND a.grantee = 0 AND a.privilege_type = 'EXECUTE'
        '''), {'schema': schema}) == 0
    reviewer = Flask('disposable-reviewer')
    reviewer.config.update(
        APP_ENV='development', TESTING=True, KAORI_REVIEWER_LOCK_SCHEMA=schema,
        INTEGRATION_CREDENTIAL_KEY=owner_app.config['INTEGRATION_CREDENTIAL_KEY'],
        SQLALCHEMY_DATABASE_URI=make_url(_DSN).set(username=role, password=password),
        SQLALCHEMY_ENGINE_OPTIONS={'connect_args': {'options': f'-c search_path={schema}', 'connect_timeout': 5}},
    )
    db.init_app(reviewer)
    try:
        with reviewer.app_context(), db.engine.connect() as connection:
            actual, bound = connection.execute(text('SELECT current_user, session_user')).one()
            assert actual == bound == role
            assert connection.scalar(text("SELECT has_column_privilege('users','password_hash','UPDATE')")) is False
            assert connection.scalar(text("SELECT has_column_privilege('users','is_super_admin','UPDATE')")) is False
            assert connection.scalar(text("SELECT has_table_privilege('audit_events','DELETE')")) is False
            assert connection.scalar(text("SELECT has_any_column_privilege('audit_events','UPDATE')")) is False
            assert connection.scalar(text(
                "SELECT has_any_column_privilege('authentication_security_policies','UPDATE')"
            )) is False
            assert connection.scalar(text("SELECT has_schema_privilege(current_schema(),'CREATE')")) is False
            from app.security.inventory_reviewer_locks import reviewer_lock_inventory_review

            assert reviewer_lock_inventory_review(_INTENT.connection_id + 1) is None
            db.session.rollback()
        yield reviewer
    finally:
        with reviewer.app_context():
            db.session.remove()
            db.engine.dispose()
        with owner_engine.begin() as connection:
            cursor = connection.connection.cursor()
            cursor.execute(sql.SQL('DROP OWNED BY {}').format(role_id))
            cursor.execute(sql.SQL('DROP ROLE {}').format(role_id))
            cursor.close()


def test_pending_http_reviewer_confirms_then_commits_once(review_store, monkeypatch):
    from cryptography.fernet import Fernet
    from flask import session
    from flask_wtf.csrf import generate_csrf

    from app.access.authentication.mfa import service as mfa
    from app.infrastructure_automation.kubernetes import inventory_review_confirmation as confirmation
    from app.models.authentication_security import AuthenticationMfaFactor
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest
    from scripts.devcontainer.inventory_editor_reviewer_session import (
        COOKIE_NAME,
        create_authenticated_pending_reviewer_app,
    )

    app, expected_request, request_id = review_store
    monkeypatch.setitem(app.config, 'INTEGRATION_CREDENTIAL_KEY', Fernet.generate_key().decode('ascii'))
    monkeypatch.setattr(service, '_read_actor', service._current_actor)
    monkeypatch.setattr(confirmation, 'shared_identity_budget', lambda _: False)
    db.session.rollback()
    AuthenticationMfaFactor.__table__.create(db.engine)
    password = 'Fixture-only-checker-5257!'
    db.session.get(User, 1).set_password(password)
    factor = AuthenticationMfaFactor(user_id=1, enabled=True, totp_secret='JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP')
    db.session.add(factor)
    db.session.commit()
    code = mfa._totp(factor.totp_secret).generate(int(datetime.now(UTC).timestamp())).decode('ascii')
    db.session.rollback()

    pending = PendingReviewerRequest(_INTENT, maker_id=2, checker_id=1, request_event_id=request_id,
                                     request_fingerprint=expected_request)
    with _scoped_reviewer_login_app(app, with_login=True) as reviewer_db:
        protected = create_authenticated_pending_reviewer_app(
            database_app=reviewer_db, pending=pending, session_key=Fernet.generate_key(),
        )

        @protected.get('/test-session')
        def issue_fixture_session():
            # Only issuance is injected. Approval uses the real signed cookie,
            # session generation/deadlines, CSRF and PostgreSQL decision service.
            session['_user_id'] = '1:8'
            session['_fresh'] = True
            session['auth_source'] = 'database'
            return {'csrf': generate_csrf()}

        http = protected.test_client()
        origin = 'https://reviewer.localhost:5444'
        challenge = http.get('/test-session', base_url=origin)
        assert challenge.status_code == 200
        headers = {'Origin': origin, 'X-CSRF-Token': challenge.json['csrf']}

        def post(path, data, *, proof_headers=headers):
            return http.post('/inventory-review/' + path, data=data, headers=proof_headers, base_url=origin)

        assert post('confirm-identity', {'password': password, 'totp_code': code},
                    proof_headers={**headers, 'X-CSRF-Token': 'wrong'}).status_code == 403
        assert post('confirm-identity', {'password': 'incorrect', 'totp_code': code}).status_code == 403
        assert AuthenticationActionProof.query.count() == 0
        assert AuthenticationMfaFactor.query.one().last_accepted_step is None
        db.session.rollback()

        confirmed = post('confirm-identity', {'password': password, 'totp_code': code})
        assert confirmed.status_code == 200
        assert confirmed.headers['Cache-Control'] == 'no-store'
        assert AuditEvent.query.count() == 1
        assert AuthenticationActionProof.query.one().consumed_at is None
        db.session.rollback()
        assert post('confirm-identity', {'password': password, 'totp_code': code}).status_code == 403

        payload = {'proof': confirmed.json['proof']}
        old_cookie = http.get_cookie(COOKIE_NAME, domain='reviewer.localhost')
        assert old_cookie is not None
        decision = post('approve', payload)
        assert decision.status_code == 200
        assert decision.json == {'review': 'approved', 'publication_authorized': False}
        # A completed browser session is cleared before a repeated decision reaches the DB.
        assert http.get_cookie(COOKIE_NAME, domain='reviewer.localhost') is None
        assert post('approve', payload).status_code == 403
        # Even a retained copy of the pre-decision cookie cannot replay the consumed proof.
        stale_browser = protected.test_client()
        stale_browser.set_cookie(COOKIE_NAME, old_cookie.value, domain='reviewer.localhost')
        assert stale_browser.post('/inventory-review/approve', data=payload, headers=headers,
                                  base_url=origin).status_code == 409
        assert AuditEvent.query.count() == 2
        assert AuthenticationActionProof.query.one().consumed_at is not None
        assert db.session.get(User, 1).auth_session_version == 8


def test_protected_reviewer_login_issues_real_session_only_after_local_mfa(review_store, monkeypatch):
    from cryptography.fernet import Fernet

    from app.access.authentication.lockout_policy import LockoutMode
    from app.access.authentication.login_protection import LoginRequestProtection
    from app.access.authentication.mfa import service as mfa
    from app.models.authentication_security import AuthenticationMfaFactor
    from scripts.devcontainer import inventory_editor_reviewer_session as reviewer
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    app, fingerprint, request_id = review_store
    monkeypatch.setitem(app.config, 'INTEGRATION_CREDENTIAL_KEY', Fernet.generate_key().decode('ascii'))
    monkeypatch.setattr(reviewer, 'check_login_request', lambda _: LoginRequestProtection(LockoutMode.DISABLED, 1))
    monkeypatch.setattr(reviewer, 'bot_token_verified', lambda token, state: True)
    db.session.rollback()
    AuthenticationMfaFactor.__table__.create(db.engine)
    checker = db.session.get(User, 1)
    password = 'Fixture-only-checker-5257!'
    checker.set_password(password)
    policy = db.session.get(AuthenticationSecurityPolicy, 1)
    if policy is None:
        policy = AuthenticationSecurityPolicy(id=1)
        db.session.add(policy)
    policy.mfa_mode = 'required_privileged'
    factor = AuthenticationMfaFactor(user_id=1, enabled=True, totp_secret='JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP')
    db.session.add(factor)
    db.session.commit()
    now = datetime.now(UTC)
    invalid = mfa._totp(factor.totp_secret).generate(int((now - timedelta(hours=1)).timestamp())).decode('ascii')
    valid = mfa._totp(factor.totp_secret).generate(int(now.timestamp())).decode('ascii')
    db.session.rollback()

    pending = PendingReviewerRequest(_INTENT, 2, 1, request_id, fingerprint)
    with _scoped_reviewer_login_app(app, with_login=True) as reviewer_db:
        protected = reviewer.create_login_enabled_pending_reviewer_app(
            database_app=reviewer_db, pending=pending, session_key=Fernet.generate_key(),
        )
        origin = 'https://reviewer.localhost:5444'
        client = protected.test_client()
        challenge = client.get('/inventory-review/session', base_url=origin)
        assert challenge.json['authenticated'] is False
        csrf = challenge.json['csrf']

        def login(code):
            return client.post('/inventory-review/session', base_url=origin,
                               data={'password': password, 'totp_code': code},
                               headers={'Origin': origin, 'X-CSRF-Token': csrf})

        assert login(invalid).status_code == 403
        assert db.session.get(User, 1).auth_session_version == 8
        db.session.rollback()
        result = login(valid)
        assert result.status_code == 200
        assert result.json['authenticated'] is True
        assert result.json['csrf'] != csrf
        assert db.session.get(User, 1).auth_session_version == 9
        assert AuthenticationActionProof.query.count() == 0
        assert AuditEvent.query.count() == 1
        db.session.rollback()
        assert client.get('/inventory-review/session', base_url=origin).json['authenticated'] is True
        assert login(valid).status_code == 403
        assert db.session.get(User, 1).auth_session_version == 9


def test_reviewer_lock_boundary_retains_the_canonical_database_locks(review_store, monkeypatch):
    from cryptography.fernet import Fernet
    from sqlalchemy.exc import OperationalError

    from app.models.authentication_security import AuthenticationMfaFactor
    from app.security.inventory_reviewer_locks import reviewer_lock_inventory_review, reviewer_locked_login_policy

    owner_app, _, request_id = review_store
    monkeypatch.setitem(owner_app.config, 'INTEGRATION_CREDENTIAL_KEY', Fernet.generate_key().decode('ascii'))
    db.session.rollback()
    AuthenticationMfaFactor.__table__.create(db.engine)
    db.session.add(AuthenticationSecurityPolicy(id=1))
    db.session.commit()
    owner_engine = db.engine

    with _scoped_reviewer_login_app(owner_app, with_login=True) as reviewer_db:
        with reviewer_db.app_context():
            assert reviewer_locked_login_policy() is not None
            assert reviewer_lock_inventory_review(_INTENT.connection_id) == request_id
            for table, row in (('authentication_security_policies', 1), ('audit_events', request_id)):
                with pytest.raises(OperationalError) as blocked, owner_engine.begin() as owner:
                    owner.execute(text("SET LOCAL lock_timeout = '200ms'"))
                    owner.execute(text(f'SELECT id FROM {table} WHERE id = :id FOR UPDATE'), {'id': row})
                assert blocked.value.orig.pgcode == '55P03'
            db.session.rollback()
        with owner_engine.begin() as owner:
            assert owner.scalar(text('SELECT id FROM audit_events WHERE id = :id FOR UPDATE'),
                                {'id': request_id}) == request_id


def test_receiver_select_only_principal_cannot_reuse_writer_locking_read(review_store):
    """The receiver cannot inherit mutation rights just to take writer locks."""
    from sqlalchemy.exc import ProgrammingError

    _, expected_request, request_id = review_store
    decision = service.record_inventory_review_decision(_INTENT, actor_id=1, expected_request=expected_request)
    audit_id = decision['review_event_id']
    read_args = dict(requester_id=2, expected_review_id=audit_id, expected_request_event_id=request_id)
    original, review = service.load_inventory_publication_approval(_REF, now=datetime.now(UTC), **read_args)
    assert original.requester_id == 2 and review.reviewer_id == 1
    db.session.rollback()

    role = f'qa_receiver_{uuid4().hex}'
    schema = db.session.scalar(text('SELECT current_schema()'))
    assert schema.startswith('qa_review_5257_') and schema.isidentifier()
    try:
        db.session.execute(text(f'CREATE ROLE {role} NOLOGIN'))
        db.session.execute(text(f'GRANT USAGE ON SCHEMA {schema} TO {role}'))
        db.session.execute(text(f'GRANT SELECT ON TABLE {schema}.audit_events TO {role}'))
        db.session.execute(text(f'SET LOCAL ROLE {role}'))
        assert db.session.scalar(text('SELECT current_user')) == role
        assert service.dispatch_inventory_approval(
            _REF.connection_id, requester_id=2, expected_review_id=audit_id, now=datetime.now(UTC),
        )[0] == _REF.fingerprint
        with pytest.raises(ProgrammingError) as error:
            service.load_inventory_publication_approval(_REF, now=datetime.now(UTC), **read_args)
        assert error.value.orig.pgcode == '42501'
        assert 'FOR UPDATE' in error.value.statement
    finally:
        db.session.rollback()

    assert AuditEvent.query.count() == Notification.query.count() == 2


def test_exact_receiver_observation_with_select_only_role(review_store):
    _, expected_request, request_id = review_store
    decision = service.record_inventory_review_decision(_INTENT, actor_id=1, expected_request=expected_request)
    audit_id = decision['review_event_id']
    schema = db.session.scalar(text('SELECT current_schema()'))
    assert schema.startswith('qa_review_5257_') and schema.isidentifier()
    role = f'qa_observer_{uuid4().hex}'
    args = dict(requester_id=2, expected_review_id=audit_id, expected_request_event_id=request_id)

    required = [
        Permission(key='integrations.manage', module='integrations', action='manage'),
        Permission(key='inventory.view', module='inventory', action='view'),
    ]
    for actor_id in (1, 2):
        role_row = Role(id=actor_id, name=f'fixture-{actor_id}', display_name=f'Fixture {actor_id}')
        db.session.add(role_row)
        role_row.role_permissions = [RolePermission(permission=p) for p in required]
        db.session.get(User, actor_id).role_record = role_row
    db.session.execute(text(f'CREATE ROLE {role} NOLOGIN'))
    db.session.execute(text(f'GRANT USAGE ON SCHEMA {schema} TO {role}'))
    db.session.execute(text(f'GRANT SELECT ON TABLE {schema}.audit_events TO {role}'))
    columns = {
        'users': 'id, role_id, auth_source, is_super_admin, is_active, deleted_at',
        'roles': 'id, is_active',
        'permissions': 'id, key',
        'role_permissions': 'role_id, permission_id',
    }
    for table, fields in columns.items():
        db.session.execute(text(f'GRANT SELECT ({fields}) ON TABLE {schema}.{table} TO {role}'))
    db.session.commit()

    def begin_read():
        db.session.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY'))
        db.session.execute(text(f'SET LOCAL ROLE {role}'))

    try:
        with pytest.raises(service.InventoryPublicationReviewDenied):
            service.observe_committed_inventory_approval(_REF, now=datetime.now(UTC), **args)
        db.session.rollback()
        begin_read()
        request, review = service.observe_committed_inventory_approval(_REF, now=datetime.now(UTC), **args)
        assert request.requester_id == 2 and review.reviewer_id == 1
        assert db.session.scalar(text("SELECT has_table_privilege('audit_events','UPDATE')")) is False
        assert db.session.scalar(text("SELECT has_table_privilege('audit_events','INSERT')")) is False
        db.session.rollback()

        begin_read()
        with pytest.raises(service.InventoryPublicationReviewDenied):
            service.observe_committed_inventory_approval(
                _REF, now=datetime.now(UTC), **{**args, 'expected_request_event_id': request_id + 1},
            )
        db.session.rollback()

        db.session.execute(text("DELETE FROM role_permissions WHERE role_id = 1"))
        db.session.commit()
        begin_read()
        with pytest.raises(service.InventoryPublicationReviewDenied):
            service.observe_committed_inventory_approval(_REF, now=datetime.now(UTC), **args)
        db.session.rollback()

        assert AuditEvent.query.count() == Notification.query.count() == 2
    finally:
        db.session.rollback()
        db.session.execute(text(f'DROP OWNED BY {role}'))
        db.session.execute(text(f'DROP ROLE {role}'))
        db.session.commit()


@pytest.mark.parametrize('case', ['read_only', 'column_write', 'broad_write', 'inherited', 'credential_read'])
def test_receiver_effective_database_boundary_on_real_login(review_store, case):
    from sqlalchemy.engine import make_url

    from scripts.devcontainer.inventory_editor_launch import verify_receiver_privileges

    admin = create_engine(_DSN, connect_args={'connect_timeout': 5})
    receiver = create_engine(make_url(_DSN).set(username='kaori_inventory_receiver', password='receiver-fixture'),
                             connect_args={'connect_timeout': 5, 'options': '-c default_transaction_read_only=on'})
    try:
        with admin.begin() as session:
            assert session.scalar(text('SELECT current_database()')) == 'kaori_test'
            session.execute(text("CREATE ROLE kaori_inventory_receiver LOGIN PASSWORD 'receiver-fixture'"))
            session.execute(text('CREATE ROLE fixture_receiver_parent NOLOGIN'))
            session.execute(text('CREATE TABLE public.qa_receiver_privileges (id int, password_hash text)'))
            session.execute(text('GRANT SELECT (id) ON public.qa_receiver_privileges TO kaori_inventory_receiver'))
            change = {
                'column_write': 'GRANT UPDATE (id) ON public.qa_receiver_privileges TO kaori_inventory_receiver',
                'broad_write': 'GRANT INSERT ON public.qa_receiver_privileges TO kaori_inventory_receiver',
                'inherited': 'GRANT fixture_receiver_parent TO kaori_inventory_receiver',
                'credential_read': 'GRANT SELECT (password_hash) ON public.qa_receiver_privileges TO kaori_inventory_receiver',
            }.get(case)
            if change:
                session.execute(text(change))
        with receiver.connect() as connection:
            assert connection.scalar(text('SELECT current_user')) == 'kaori_inventory_receiver'
            if case == 'read_only':
                verify_receiver_privileges(connection)
            else:
                with pytest.raises(ValueError, match='privileges'):
                    verify_receiver_privileges(connection)
    finally:
        receiver.dispose()
        with admin.begin() as session:
            session.execute(text('DROP TABLE IF EXISTS public.qa_receiver_privileges'))
            session.execute(text('DROP ROLE IF EXISTS kaori_inventory_receiver'))
            session.execute(text('DROP ROLE IF EXISTS fixture_receiver_parent'))
        admin.dispose()


@pytest.mark.parametrize('case', ['exact', 'existing', 'missing_table'])
def test_installer_provisions_receiver_with_only_positive_select_allowlist(review_store, case):
    import json
    from contextlib import closing

    import psycopg2
    from psycopg2 import sql
    from sqlalchemy.engine import make_url

    from scripts.devcontainer.inventory_editor_launch import (
        qualify_receiver_database_material,
        verify_receiver_privileges,
    )
    from scripts.server_database_boundary import (
        INVENTORY_RECEIVER_READ_COLUMNS,
        provision_editor_inventory_receiver,
    )

    dsn = make_url(_DSN)
    admin = create_engine(dsn, isolation_level='AUTOCOMMIT')
    with admin.connect() as connection:
        assert connection.scalar(text('SELECT current_database()')) == 'kaori_test'
        connection.execute(text('CREATE DATABASE kaori'))
    native_dsn = dsn.set(database='kaori').render_as_string(hide_password=False)
    role = 'kaori_inventory_receiver'
    try:
        with closing(psycopg2.connect(native_dsn)) as owner:
            with owner, owner.cursor() as cursor:
                for table, columns in INVENTORY_RECEIVER_READ_COLUMNS.items():
                    if case == 'missing_table' and table == 'users':
                        continue
                    fields = [sql.SQL('{} text').format(sql.Identifier(col)) for col in columns]
                    if table == 'users':
                        fields.append(sql.SQL('password_hash text'))
                    cursor.execute(sql.SQL('CREATE TABLE public.{} ({})').format(
                        sql.Identifier(table), sql.SQL(', ').join(fields),
                    ))
                if case == 'existing':
                    cursor.execute('CREATE ROLE kaori_inventory_receiver NOLOGIN')
            if case != 'exact':
                with pytest.raises((RuntimeError, psycopg2.Error)), owner, owner.cursor() as cursor:
                    provision_editor_inventory_receiver(cursor, database_version=4)
                with owner, owner.cursor() as cursor:
                    cursor.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname = %s", (role,))
                    assert cursor.fetchone() == ((False,) if case == 'existing' else None)
                return
            with owner, owner.cursor() as cursor:
                payload = json.loads(provision_editor_inventory_receiver(cursor, database_version=4))
        assert payload['version'] == 4
        url = qualify_receiver_database_material(payload['material'])
        local = url.set(host='127.0.0.1', port=55432, query={})
        engine = create_engine(local, connect_args={'options': '-c default_transaction_read_only=on'})
        try:
            with engine.connect() as connection:
                verify_receiver_privileges(connection)
                assert connection.scalar(text("SELECT current_user")) == role
                assert connection.scalar(text("SELECT has_column_privilege('users','id','SELECT')")) is True
                assert connection.scalar(text("SELECT has_column_privilege('users','password_hash','SELECT')")) is False
                assert connection.scalar(text("SELECT has_any_column_privilege('users','UPDATE')")) is False
                assert connection.scalar(text("SELECT has_table_privilege('users','SELECT')")) is False
        finally:
            engine.dispose()
    finally:
        with admin.connect() as connection:
            connection.execute(text('DROP DATABASE IF EXISTS kaori'))
            connection.execute(text('DROP ROLE IF EXISTS kaori_inventory_receiver'))
        admin.dispose()


def _connected_inventory_fixture():
    from dataclasses import replace

    from app.infrastructure_automation.kubernetes.inventory_document import digest
    from app.infrastructure_automation.kubernetes.inventory_kv import stored_document

    inventory = {
        'schema': 'kaori.kubespray.inventory_config.v1', 'connection_id': _INTENT.connection_id,
        'execution_authorized': False,
        'hosts': [{'name': name, 'role': role, 'address': f'192.168.50.{index}', 'ssh_port': 22}
                  for index, (name, role) in enumerate(
                      [('cp', 'control_plane'), ('worker-a', 'worker'), ('worker-b', 'worker')], 1)],
        'config': {'pod_cidr': _INTENT.pod_cidr, 'service_cidr': _INTENT.service_cidr},
    }
    reference = replace(_REF, fingerprint=digest(stored_document(_REF, inventory)))
    return reference, inventory


@pytest.mark.parametrize('review_store', [_connected_inventory_fixture()[0]], indirect=True)
def test_connected_checker_login_proof_ipc_and_inventory_readback(review_store, monkeypatch, tmp_path):
    """Join the canonical review transaction to provider read-back in one fixture.

    PostgreSQL and Unix frames are real. Bot/Redis policy and OpenBao HTTP are
    fixtures here; this is not installed-role or live provider admission.
    """
    import json
    import os
    import socket
    from threading import Thread
    from unittest.mock import Mock

    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.access.authentication.lockout_policy import LockoutMode
    from app.access.authentication.login_protection import LoginRequestProtection
    from app.access.authentication.mfa import service as mfa
    from app.access.authentication.results import LocalCredentialProof
    from app.access.authentication.services import record_successful_authentication
    from app.infrastructure_automation.kubernetes import editor_inventory_publish_authority as authority
    from app.infrastructure_automation.kubernetes import inventory_publication_handoff as publication
    from app.infrastructure_automation.kubernetes import inventory_review_confirmation as confirmation
    from app.infrastructure_automation.kubernetes import inventory_store
    from app.infrastructure_automation.kubernetes.inventory_kv import (
        render_inventory_publication_policy,
        stored_document,
    )
    from app.integrations.secrets_management.secrets_pki.providers import automation_inventory_store as adapter
    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
    from app.models.authentication_security import AuthenticationMfaFactor
    from scripts import inventory_native_publish as writer
    from scripts.devcontainer import inventory_editor_decision_ipc as ipc
    from scripts.devcontainer import inventory_editor_reviewer_session as reviewer
    from scripts.devcontainer import inventory_editor_runtime as review_runtime
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    app, request_fingerprint, request_id = review_store
    monkeypatch.setitem(app.config, 'INTEGRATION_CREDENTIAL_KEY', Fernet.generate_key().decode('ascii'))
    monkeypatch.setattr(reviewer, 'check_login_request', lambda _: LoginRequestProtection(LockoutMode.DISABLED, 1))
    monkeypatch.setattr(reviewer, 'bot_token_verified', lambda token, state: True)
    monkeypatch.setattr(service, '_read_actor', service._current_actor)
    monkeypatch.setattr(service, '_observe_review_actor', service._current_actor)
    monkeypatch.setattr(confirmation, 'shared_identity_budget', lambda _: False)
    secret = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'
    password = 'Fixture-only-checker-5257!'
    db.session.rollback()
    AuthenticationMfaFactor.__table__.create(db.engine)
    db.session.get(User, 1).set_password(password)
    maker_password = 'Fixture-only-maker-5257!'
    maker_role = Role(id=2, name='fixture_maker', display_name='Fixture maker')
    db.session.add(maker_role)
    maker = db.session.get(User, 2)
    maker.role_id = 2
    maker.auth_source = 'database'
    maker.set_password(maker_password)
    db.session.add(AuthenticationSecurityPolicy(id=1, mfa_mode='required_privileged'))
    db.session.add(AuthenticationMfaFactor(user_id=1, enabled=True, totp_secret=secret))
    db.session.commit()
    reference, inventory = _connected_inventory_fixture()
    document = stored_document(reference, inventory)
    readback = {'data': {'data': {'document': document},
                        'metadata': {'version': 1, 'destroyed': False, 'deletion_time': ''}}}
    pending = PendingReviewerRequest(_INTENT, 2, 1, request_id, request_fingerprint)
    uid = os.geteuid()
    assert uid > 0
    completed = []
    scope = publication.PublisherScope(_INTENT.cluster_id, _INTENT.connection_id, _INTENT.provider_id, 1000, 1201)
    monkeypatch.setattr(publication, 'publisher_scope', lambda: scope)
    monkeypatch.setattr(inventory_store, 'reference_for_inventory_review', lambda _: reference)
    monkeypatch.setattr(inventory_store, 'reference_for_inventory_observation', lambda _: reference)
    key = Ed25519PrivateKey.generate()
    grant_inbox = []

    def deliver_once(grant):
        grant_inbox.append(grant)
        if os.environ.get('KAORI_FIXTURE_DROP_GRANT_ACK') == '1':
            raise OSError('fixture grant acknowledgement lost')

    custody = tmp_path / 'reviewer-custody'
    custody.mkdir(mode=0o700)
    project = 'kaori-dev-fresh-vscode-' + 'c' * 16
    for name, content in {
        'binding.json': json.dumps({
            'schema': 'kaori.inventory.editor_reviewer_binding.v1', 'project': project,
            'cluster': scope.cluster, 'connection': scope.connection, 'reviewer_id': 1,
        }).encode(),
        'root.key': key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()),
        'root.pub': key.public_key().public_bytes_raw().hex().encode(),
    }.items():
        material = custody / name
        material.write_bytes(content)
        material.chmod(0o600)
    installer_socket = tmp_path / 'grant.sock'

    def receive_fixture(path, grant):
        assert path == installer_socket
        deliver_once(grant)

    monkeypatch.setattr(review_runtime, 'deliver_to_installer', receive_fixture)
    with pytest.raises(ValueError, match='signer binding'):
        review_runtime.pending_publication_handoff(
            pending=pending, scope=scope, project='different', signer_custody=custody, installer_socket=installer_socket,
        )
    committed_decisions = []
    restored_at = None

    def wait_for_maker(intent, reviewed_at):
        assert restored_at is not None and restored_at >= reviewed_at
        assert not grant_inbox and not transport._request.called
        return review_runtime.await_canonical_maker_readiness(
            intent, reviewed_at, restored=lambda: restored_at, stopping=lambda: False,
            observe=lambda restored, now: review_runtime.observe_canonical_maker_activity(intent.actor, restored, now),
        )

    handoff = review_runtime.pending_publication_handoff(
        pending=pending, scope=scope, project=project, signer_custody=custody, installer_socket=installer_socket,
        await_maker=wait_for_maker,
    )

    def after_commit(decision):
        # Mirror deferred IPC: the checker response commits before the normal
        # maker session is available; retain the exact decision, not a grant.
        committed_decisions.append(decision)
    fixture_ca = os.environ.get('KAORI_QA_OPENBAO_CA')
    raw_transport = None
    if fixture_ca:
        endpoint = 'https://127.0.0.1:58200'
        monkeypatch.setenv('KAORI_QA_OPENBAO_ORIGIN', endpoint)
        raw_transport = KV2HTTPTransport(endpoint=endpoint, policy=KV2TransportPolicy(
            'OpenBao disposable fixture', 'KAORI_QA_OPENBAO_ORIGIN', 'KAORI_QA_OPENBAO_CA',
        ))
        root_fixture = os.environ['KAORI_QA_OPENBAO_SYNTHETIC_ROOT']
        # The pinned loopback deployment and fixture-only token are created by the
        # networkless test runner; do not connect to any configured KAORI provider.
        assert raw_transport._request('/v1/sys/mounts/kaori-automation', method='POST',
                                      token=root_fixture, payload={'type': 'kv', 'options': {'version': '2'}})[0] == 204
        assert raw_transport._request('/v1/sys/policies/acl/fixture-publisher', method='PUT', token=root_fixture,
                                      payload={'policy': render_inventory_publication_policy(reference)})[0] == 204
        status, minted = raw_transport._request('/v1/auth/token/create', method='POST', token=root_fixture,
                                               payload={'policies': ['fixture-publisher'], 'no_default_policy': True,
                                                        'ttl': '2m', 'renewable': False})
        assert status == 200 and isinstance(minted.get('auth', {}).get('client_token'), str)
        provider_token = minted['auth']['client_token']
        assert raw_transport._request('/v1/kaori-automation/data/unrelated', token=provider_token)[0] == 403
        transport = SimpleNamespace(_request=Mock(wraps=raw_transport._request))
    else:
        provider_token = 'fixture'
        transport = Mock()
        transport._request.side_effect = [(404, {}), (200, {'data': {'version': 1}}), (200, readback)]

    with _scoped_reviewer_login_app(app, with_login=True) as fixture_db:
        def roundtrip(**frame):
            sender, receiver_socket = socket.socketpair()
            with sender, receiver_socket:
                def receive():
                    completed.append(ipc.receive_inventory_decision(
                        receiver_socket, authentication_uid=uid, database_app=fixture_db, pending=pending,
                        after_commit=after_commit,
                    ))

                thread = Thread(target=receive, daemon=True)
                thread.start()
                try:
                    ipc.send_inventory_decision(sender, reviewer_uid=uid, **frame)
                finally:
                    thread.join(timeout=4)
                    assert not thread.is_alive()

        protected = reviewer.create_login_enabled_pending_reviewer_app(
            database_app=fixture_db, pending=pending, session_key=Fernet.generate_key(), handoff_decision=roundtrip,
        )
        client = protected.test_client()
        origin = 'https://reviewer.localhost:5444'

        def post(action, csrf, data):
            return client.post('/inventory-review/' + action, base_url=origin,
                               headers={'Origin': origin, 'X-CSRF-Token': csrf}, data=data)

        challenge = client.get('/inventory-review/session', base_url=origin)
        assert challenge.json['authenticated'] is False
        csrf = challenge.json['csrf']
        now = datetime.now(UTC)
        old_code = mfa._totp(secret).generate(int((now - timedelta(hours=1)).timestamp())).decode()
        login_code = mfa._totp(secret).generate(int(now.timestamp())).decode()
        assert post('session', csrf, {'password': password, 'totp_code': old_code}).status_code == 403
        signed_in = post('session', csrf, {'password': password, 'totp_code': login_code})
        assert signed_in.status_code == 200 and signed_in.json['authenticated'] is True
        csrf = signed_in.json['csrf']
        with app.app_context():
            assert db.session.get(User, 1).auth_session_version == 9
            db.session.rollback()
        assert post('confirm-identity', csrf, {'password': password, 'totp_code': login_code}).status_code == 403
        next_step = now + timedelta(seconds=31)

        class StepClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return next_step if tz is not None else next_step.replace(tzinfo=None)

        monkeypatch.setattr(mfa, 'datetime', StepClock)
        step_code = mfa._totp(secret).generate(int(next_step.timestamp())).decode()
        confirmed = post('confirm-identity', csrf, {'password': password, 'totp_code': step_code})
        assert confirmed.status_code == 200
        assert not transport._request.called
        assert completed == [] and not grant_inbox
        with app.app_context():
            assert AuthenticationActionProof.query.one().consumed_at is None
            audit_before = AuditEvent.query.count()
            notices_before = Notification.query.count()
            db.session.rollback()
        body = {'proof': confirmed.json['proof']}
        old_cookie = client.get_cookie(reviewer.COOKIE_NAME, domain='reviewer.localhost')
        assert old_cookie is not None
        approved = post('approve', csrf, body)
        assert approved.status_code == 200 and approved.json['publication_authorized'] is False
        assert completed == [True] and len(committed_decisions) == 1 and not grant_inbox
        assert not transport._request.called
        assert client.get_cookie(reviewer.COOKIE_NAME, domain='reviewer.localhost') is None
        assert post('approve', csrf, body).status_code == 403 and completed == [True]
        stale_browser = protected.test_client()
        stale_browser.set_cookie(reviewer.COOKIE_NAME, old_cookie.value, domain='reviewer.localhost')
        stale_response = stale_browser.post('/inventory-review/approve', base_url=origin,
                                            headers={'Origin': origin, 'X-CSRF-Token': csrf}, data=body)
        assert stale_response.status_code == 409 and completed == [True, False]
        assert not grant_inbox and len(committed_decisions) == 1
        with app.app_context():
            assert db.session.get(User, 1).auth_session_version == 9
            assert AuthenticationActionProof.query.one().consumed_at is not None
            assert AuditEvent.query.count() == audit_before + 1
            assert Notification.query.count() == notices_before + 1
            decision_id = AuditEvent.query.order_by(AuditEvent.id.desc()).first().id
            db.session.rollback()
            original, committed = service.load_inventory_publication_approval(
                reference, now=datetime.now(UTC), requester_id=2, expected_review_id=decision_id,
                expected_request_event_id=request_id,
            )
            assert original.requester_id == 2 and committed.reviewer_id == 1
            db.session.rollback()

        restored_at = datetime.now(UTC)
        with fixture_db.app_context():
            assert review_runtime.observe_canonical_maker_activity(2, restored_at, datetime.now(UTC)) is False
        with app.app_context():
            maker = db.session.get(User, 2)
            assert maker.check_password(maker_password)
            generation = maker.auth_session_version
            assert record_successful_authentication(
                maker, source='database', client_ip='127.0.0.1',
                local_credential_proof=LocalCredentialProof(password_hash=maker.password_hash, generation=generation),
            ) > generation
            db.session.rollback()
        with fixture_db.app_context():
            if os.environ.get('KAORI_FIXTURE_DROP_GRANT_ACK') == '1':
                with pytest.raises(OSError):
                    handoff(committed_decisions[0])
            else:
                handoff(committed_decisions[0])
            assert len(grant_inbox) == 1
            grant_payload = json.loads(grant_inbox[0])['payload']
            issued_at = datetime.fromisoformat(grant_payload['issued_at'])
            assert restored_at <= issued_at and datetime.fromisoformat(grant_payload['expires_at']) - issued_at <= timedelta(minutes=2)
            with pytest.raises(ValueError):
                handoff(committed_decisions[0])
        assert len(grant_inbox) == 1 and not transport._request.called

    def publish(approved, intent, http):
        assert approved.fingerprint == reference.fingerprint and intent == _INTENT
        adapter._verify_or_publish(
            http, reference.path, document, reference.fingerprint, token=provider_token, publish=True,
        )

    pin = key.public_key().public_bytes_raw().hex().encode()
    monkeypatch.setattr(writer, 'editor_publication_deadline', lambda approved, *, now:
                        authority.verify_editor_publication_grant(approved, raw=grant_inbox[0], pin=pin, now=now))
    monkeypatch.setattr(writer, 'publish_once', publish)
    dispatch = publication.PublicationDispatch(scope, 2, decision_id)
    with app.app_context():
        writer.process_dispatch(dispatch, tmp_path, transport, require_editor_grant=True)
        with pytest.raises(FileExistsError):
            writer.process_dispatch(dispatch, tmp_path, transport, require_editor_grant=True)
    assert transport._request.call_count == 3
    assert transport._request.call_args_list[1].kwargs['payload']['options'] == {'cas': 0}

    if raw_transport is not None:
        version_status, version = raw_transport._request(reference.path, token=provider_token, kv2_version=1)
        assert version_status == 200 and adapter._exact_readback(version, document)
        print('OPENBAO_FIXTURE_VERSION=1 EXACT_READBACK=PASS OUT_OF_SCOPE=DENIED')
        output = os.environ.get('KAORI_QA_INVENTORY_READBACK_OUTPUT')
        if output:
            from pathlib import Path
            Path(output).write_text(json.dumps(version['data']['data']['document']['inventory']), encoding='utf-8')


def test_independent_binding_observation_leaves_review_and_proofs_unchanged(review_store, monkeypatch):
    from cryptography.fernet import Fernet

    from app.infrastructure_automation.kubernetes import inventory_review_confirmation as confirmation
    from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublicationReviewDenied
    from app.infrastructure_automation.kubernetes.inventory_review_confirmation import (
        observe_inventory_approval_binding,
        observe_inventory_approval_snapshot,
    )

    app, fingerprint, request_id = review_store
    reference = service.reference_for_inventory_review(_INTENT)
    monkeypatch.setattr(confirmation, 'reference_and_topology_for_inventory_review', lambda _: (reference, 1, 2))
    monkeypatch.setitem(app.config, 'INTEGRATION_CREDENTIAL_KEY', Fernet.generate_key().decode('ascii'))
    from app.models.authentication_security import AuthenticationMfaFactor

    monkeypatch.setattr(service, '_read_actor', service._current_actor)
    db.session.rollback()
    AuthenticationMfaFactor.__table__.create(db.engine)
    with _scoped_reviewer_login_app(app, with_login=False) as reviewer_db, reviewer_db.app_context():
        args = dict(checker_id=1, session_generation=8, request_event_id=request_id, expected_request=fingerprint)
        binding, expiry = observe_inventory_approval_binding(_INTENT, **args)
        assert (binding.actor_id, binding.session_generation) == (1, 8)
        assert len(binding.intent_digest) == 64 and expiry > datetime.now(UTC)
        assert not db.session().in_transaction()
        projected_binding, projected_expiry, snapshot = observe_inventory_approval_snapshot(_INTENT, **args)
        assert (projected_binding, projected_expiry) == (binding, expiry)
        assert (snapshot.fingerprint, snapshot.control_planes, snapshot.workers) == (reference.fingerprint, 1, 2)
        assert not db.session().in_transaction()
        from dataclasses import replace

        monkeypatch.setattr(confirmation, 'reference_and_topology_for_inventory_review',
                            lambda _: (replace(reference, fingerprint='0' * 64), 1, 2))
        with pytest.raises(InventoryPublicationReviewDenied):
            observe_inventory_approval_snapshot(_INTENT, **args)
        assert not db.session().in_transaction()
        with pytest.raises(InventoryPublicationReviewDenied):
            observe_inventory_approval_binding(_INTENT, **(args | {'request_event_id': request_id + 1}))
        assert not db.session().in_transaction()
    assert AuditEvent.query.one().action == service._REQUESTED
    assert AuthenticationActionProof.query.count() == 0


@pytest.mark.parametrize('case', ['commit', 'rollback', 'unqualified_owner'])
def test_native_pending_roles_preserve_nocreaterole_migrator(review_store, case, monkeypatch):
    """Exercise actual native role split on the existing disposable QA server."""
    from contextlib import closing

    import psycopg2
    from sqlalchemy.engine import make_url

    from scripts.server_database_boundary import (
        INVENTORY_RECEIVER_READ_COLUMNS,
        provision_native_pending_inventory_roles,
    )

    dsn = make_url(_DSN)
    admin = create_engine(dsn, isolation_level='AUTOCOMMIT')
    names = ('kaori_inventory_receiver', 'kaori_inventory_reviewer', 'kaori_inventory_authentication')
    with admin.connect() as connection:
        assert connection.scalar(text('SELECT current_database()')) == 'kaori_test'
        for role in ('kaori_migrator', 'kaori_runtime'):
            connection.execute(text(f'CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                                    'NOREPLICATION NOBYPASSRLS NOINHERIT'))
        connection.execute(text('CREATE DATABASE kaori OWNER kaori_migrator'))
    native = dsn.set(database='kaori')
    engine = create_engine(native)
    try:
        with engine.begin() as connection:
            connection.execute(text('ALTER SCHEMA public OWNER TO kaori_migrator'))
            connection.execute(text('REVOKE ALL ON SCHEMA public FROM PUBLIC'))
            connection.execute(text('REVOKE ALL ON DATABASE kaori FROM PUBLIC'))
            connection.execute(text('SET LOCAL ROLE kaori_migrator'))
            tables = db.Model.metadata.tables
            required = set(INVENTORY_RECEIVER_READ_COLUMNS) | {
                'users', 'roles', 'permissions', 'role_permissions', 'audit_events', 'notifications',
                'authentication_action_proofs', 'authentication_security_policies', 'identity_providers',
                'external_identity_links', 'authentication_mfa_factors', 'integration_instances',
                'automation_inventory_assignments', 'automation_host_assets', 'openbao_instances',
            }
            while True:
                more = {fk.column.table.name for name in required for fk in tables[name].foreign_keys}
                if more <= required:
                    break
                required |= more
            db.Model.metadata.create_all(bind=connection, tables=[tables[name] for name in required])
        with closing(psycopg2.connect(native.render_as_string(hide_password=False))) as owner:
            if case == 'unqualified_owner':
                with pytest.raises(RuntimeError, match='bundled native bootstrap'), owner, owner.cursor() as cursor:
                    cursor.execute('SET LOCAL ROLE kaori_migrator')
                    provision_native_pending_inventory_roles(cursor, database_version=4, connection_id=2,
                                                            maker_id=10, checker_id=11)
            elif case == 'rollback':
                with pytest.raises(RuntimeError, match='simulated custody failure'), owner, owner.cursor() as cursor:
                    provision_native_pending_inventory_roles(cursor, database_version=4, connection_id=2,
                                                            maker_id=10, checker_id=11)
                    raise RuntimeError('simulated custody failure')
            else:
                with owner, owner.cursor() as cursor:
                    result = provision_native_pending_inventory_roles(cursor, database_version=4, connection_id=2,
                                                                      maker_id=10, checker_id=11)
                    assert set(result) == {'receiver_db', 'reviewer_db', 'authentication_db'}
                    cursor.execute('SELECT current_user')
                    assert cursor.fetchone() == ('postgres',)
            with owner, owner.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM pg_roles WHERE rolname = ANY(%s)", (list(names),))
                assert cursor.fetchone() == (3 if case == 'commit' else 0,)
                cursor.execute("SELECT bool_and(NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls)) "
                               "FROM pg_roles WHERE rolname IN ('kaori_migrator','kaori_runtime')")
                assert cursor.fetchone() == (True,)
                if case == 'commit':
                    cursor.execute("SELECT count(*) FROM pg_proc p JOIN pg_roles r ON p.proowner=r.oid "
                                   "WHERE (p.proname LIKE 'kaori_reviewer_lock_%%' "
                                   "OR p.proname='kaori_authentication_lock_login_policy') "
                                   "AND r.rolname='kaori_migrator' AND p.prosecdef")
                    assert cursor.fetchone()[0] >= 3
                    cursor.execute("SELECT bool_and(NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls "
                                   "OR rolinherit)) FROM pg_roles WHERE rolname=ANY(%s)", (list(names),))
                    assert cursor.fetchone() == (True,)
                    cursor.execute("SELECT has_table_privilege('kaori_inventory_authentication',"
                                   "'public.audit_events','INSERT'), "
                                   "has_table_privilege('kaori_inventory_receiver','public.audit_events','UPDATE')")
                    assert cursor.fetchone() == (False, False)
            if case == 'commit':
                import json

                from scripts.devcontainer.inventory_publisher_activation import verify_recovery_role_catalog

                for role in ('receiver', 'reviewer', 'authentication'):
                    url = make_url(json.loads(result[role + '_db'])['material']['DATABASE_URL'])
                    with closing(psycopg2.connect(host='127.0.0.1', port=55432, dbname='kaori',
                                                  user=url.username, password=url.password)) as restricted:
                        restricted.set_session(readonly=True)
                        with restricted, restricted.cursor() as cursor:
                            verify_recovery_role_catalog(cursor, role=role)
                # Rehearse exact legacy-view compatibility against the existing role:
                # case is production-equivalent OLD view, not a re-created role.
                from psycopg2 import sql

                from scripts.server_database_boundary import (
                    _pending_authentication_audit_view_statement,
                    reconcile_pending_authentication_audit_view,
                )
                with owner, owner.cursor() as cursor:
                    cursor.execute(_pending_authentication_audit_view_statement(
                        sql.Identifier('kaori_pending_inventory_auth', 'notifications'),
                        checker_id=11, connection_id=None, operation='CREATE OR REPLACE VIEW',
                    ))
                    reconcile_pending_authentication_audit_view(cursor, checker_id=11, connection_id=2)
                    reconcile_pending_authentication_audit_view(cursor, checker_id=11, connection_id=2)
                # Canonical proof issuance must use the real checker-scoped role,
                # not the ordinary web role or the fixture database owner.
                from cryptography.fernet import Fernet

                from app.access.authentication.action_proof import InventoryDecisionProofBinding
                from app.access.authentication.mfa import service as mfa
                from app.infrastructure_automation.kubernetes import inventory_review_confirmation as confirmation
                from app.models.authentication_security import AuthenticationMfaFactor
                from scripts.devcontainer.inventory_editor_launch import confirm_canonical_inventory_identity
                from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

                key = Fernet.generate_key().decode('ascii')
                fixture_owner = Flask('disposable-native-owner')
                fixture_owner.config.update(APP_ENV='development', SQLALCHEMY_DATABASE_URI=native,
                                            INTEGRATION_CREDENTIAL_KEY=key)
                db.init_app(fixture_owner)
                now = datetime.now(UTC)
                password = 'Fixture-only-native-proof-5257!'
                secret = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'
                with fixture_owner.app_context():
                    checker = User(id=11, username='native-checker', email='native-checker@test.invalid',
                                   is_super_admin=True, auth_source='database', auth_session_version=7,
                                   auth_session_issued_at=now, auth_session_activity_at=now)
                    checker.set_password(password)
                    db.session.add(checker)
                    db.session.add(AuthenticationSecurityPolicy(id=1, mfa_mode='optional'))
                    db.session.flush()
                    db.session.add(AuthenticationMfaFactor(user_id=11, enabled=True, totp_secret=secret))
                    db.session.commit()
                    assert db.session.scalar(text(
                        "SELECT has_column_privilege('kaori_runtime','public.authentication_action_proofs','token_digest','INSERT')"
                    )) is False
                    db.session.remove()
                    db.engine.dispose()

                auth_uri = make_url(json.loads(result['authentication_db'])['material']['DATABASE_URL'])
                proof_app = Flask('disposable-scoped-authentication')
                proof_app.config.update(APP_ENV='development', INTEGRATION_CREDENTIAL_KEY=key,
                                        SQLALCHEMY_DATABASE_URI=auth_uri.set(host='127.0.0.1', port=55432, query={}))
                db.init_app(proof_app)
                pending = PendingReviewerRequest(
                    LocalInventoryStoreIntent(2, 1, _INTENT.cluster_id, 'kaori-automation', '10.0.0.0/16', '10.1.0.0/16'),
                    10, 11, 19, 'b'*64,
                )
                binding = InventoryDecisionProofBinding(11, 7, 'a'*64)
                expiry = now + timedelta(minutes=3)
                snapshot = confirmation.InventoryReviewSnapshot('c'*64, 1, 2)
                args = dict(checker_id=11, session_generation=7, request_event_id=19, expected_request='b'*64)
                monkeypatch.setattr(confirmation, 'shared_identity_budget', lambda _: False)
                code = mfa._totp(secret).generate(int(now.timestamp())).decode()
                def observe(**identity):
                    assert identity == args
                    return binding, expiry, snapshot
                try:
                    from sqlalchemy.exc import ProgrammingError

                    with proof_app.test_request_context(
                        '/platform-operations/infrastructure-automation/3/inventory-publication-decision', method='POST',
                    ), pytest.raises(ProgrammingError, match='check option') as denied:
                        confirm_canonical_inventory_identity(
                            proof_app, pending, observe, expected_observation=(binding, expiry),
                            password=password, totp_code=code, **args,
                        )
                    assert denied.value.orig.pgcode == '44000'
                    with proof_app.test_request_context(
                        '/platform-operations/infrastructure-automation/2/inventory-publication-decision', method='POST',
                    ):
                        with pytest.raises(mfa.MfaVerificationError):
                            confirm_canonical_inventory_identity(
                                proof_app, pending, observe, expected_observation=(binding, expiry),
                                password='incorrect-fixture', totp_code=code, **args,
                            )
                        proof = confirm_canonical_inventory_identity(
                            proof_app, pending, observe, expected_observation=(binding, expiry),
                            password=password, totp_code=code, **args,
                        )
                        assert len(proof) == 43
                        with pytest.raises(mfa.MfaVerificationError):
                            confirm_canonical_inventory_identity(
                                proof_app, pending, observe, expected_observation=(binding, expiry),
                                password=password, totp_code=code, **args,
                            )
                finally:
                    with proof_app.app_context():
                        db.session.remove()
                        db.engine.dispose()
                with fixture_owner.app_context():
                    row = AuthenticationActionProof.query.one()
                    assert row.user_id == 11 and row.intent_digest == binding.intent_digest
                    assert row.consumed_at is None and row.cancelled_at is None
                    assert AuditEvent.query.count() == 0
                    db.session.remove()
                    db.engine.dispose()

                # Actual privilege drift in the disposable database must fail.
                with owner, owner.cursor() as cursor:
                    cursor.execute('GRANT UPDATE ON public.users TO kaori_inventory_receiver')
                url = make_url(json.loads(result['receiver_db'])['material']['DATABASE_URL'])
                with closing(psycopg2.connect(host='127.0.0.1', port=55432, dbname='kaori',
                                              user=url.username, password=url.password)) as restricted:
                    restricted.set_session(readonly=True)
                    with restricted, restricted.cursor() as cursor, pytest.raises(ValueError, match='privileges differ'):
                        verify_recovery_role_catalog(cursor, role='receiver')
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text('DROP DATABASE IF EXISTS kaori'))
            for role in (*names, 'kaori_runtime', 'kaori_migrator'):
                connection.execute(text(f'DROP ROLE IF EXISTS {role}'))
        admin.dispose()


def test_canonical_keyring_owner_issues_proof_without_reviewer_keyring(review_store, monkeypatch, tmp_path):
    """Feasibility: only canonical Authentication decrypts MFA; Reviewer consumes proof."""
    import json

    from cryptography.fernet import Fernet

    from app.access.authentication.action_proof import ActionProofDenied
    from app.access.authentication.local_database import DatabaseAuthProvider
    from app.access.authentication.lockout_policy import LockoutMode
    from app.access.authentication.login_protection import LoginRequestProtection
    from app.access.authentication.mfa import service as mfa
    from app.infrastructure_automation.kubernetes import inventory_review_confirmation as confirmation
    from app.models.authentication_security import AuthenticationMfaFactor
    from app.security.credentials import init_integration_keyring
    from app.security.integration_keyring_material import SCHEMA

    owner, request_fingerprint, request_id = review_store
    key = Fernet.generate_key().decode("ascii")
    owner.config["INTEGRATION_CREDENTIAL_KEY"] = key
    monkeypatch.setattr(service, "_read_actor", service._current_actor)
    reference = service.reference_for_inventory_review(_INTENT)
    monkeypatch.setattr(confirmation, "reference_and_topology_for_inventory_review", lambda _: (reference, 1, 2))
    monkeypatch.setattr(confirmation, "shared_identity_budget", lambda _: False)
    db.session.rollback()
    AuthenticationMfaFactor.__table__.create(db.engine)
    checker = db.session.get(User, 1)
    password = "Fixture-only-checker-5257!"
    checker.set_password(password)
    policy = db.session.get(AuthenticationSecurityPolicy, 1)
    if policy is None:
        policy = AuthenticationSecurityPolicy(id=1)
        db.session.add(policy)
    policy.mfa_mode = "optional"
    secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    db.session.add(AuthenticationMfaFactor(user_id=1, enabled=True, totp_secret=secret))
    db.session.commit()
    material = tmp_path / "integration-keyring.json"
    material.write_text(json.dumps({"version": 1, "material": {
        "schema": SCHEMA, "current": key, "previous": [],
    }}), encoding="utf-8")
    material.chmod(0o600)
    with _scoped_reviewer_login_app(owner, with_login=True) as independent:
        # No copy of the fixture's canonical keyring is retained by the Reviewer.
        independent.config.pop("INTEGRATION_CREDENTIAL_KEY")
        owner.config.pop("INTEGRATION_CREDENTIAL_KEY")
        owner.config.update(
            INTEGRATION_CREDENTIAL_KEY_SOURCE="protected-file",
            INTEGRATION_KEYRING_FILE=str(material),
            INTEGRATION_OPENBAO_VERSION="1",
        )
        init_integration_keyring(owner)
        now = datetime.now(UTC)
        primary = DatabaseAuthProvider().authenticate(
            "checker-fixture", password, protection=LoginRequestProtection(LockoutMode.DISABLED, 1),
        )
        assert primary.success and primary.local_credential_proof is not None
        assert primary.user is not None
        window = mfa.PendingMfaWindow(
            expected_generation=primary.local_credential_proof.generation,
            expires_at=now.timestamp() + 60,
        )
        expired_code = mfa._totp(secret).generate(int((now - timedelta(hours=1)).timestamp())).decode()
        with pytest.raises(mfa.MfaVerificationError):
            mfa.complete_pending_mfa_login(
                primary.user, expired_code, source="database", window=window, enrollment=False,
                remember_requested=False, client_ip="127.0.0.1",
            )
        assert db.session.get(User, 1).auth_session_version == 8
        db.session.rollback()
        valid = mfa._totp(secret).generate(int(now.timestamp())).decode()
        with owner.test_request_context("/auth/login", method="POST"):
            admission = mfa.complete_pending_mfa_login(
                primary.user, valid, source="database", window=window, enrollment=False,
                remember_requested=False, client_ip="127.0.0.1",
            )
        assert admission.generation == 9
        db.session.rollback()
        args = dict(checker_id=1, session_generation=9, request_event_id=request_id,
                    expected_request=request_fingerprint)
        def observe(**identity):
            with independent.app_context():
                return confirmation.observe_inventory_approval_snapshot(_INTENT, **identity)

        delivered = []

        def deliver(**identity):
            with independent.app_context():
                decision = confirmation.commit_inventory_approval_with_proof(_INTENT, **identity)
                delivered.append(decision["review_event_id"])

        authority = confirmation.CanonicalInventoryReviewAuthority(
            intent=_INTENT, checker_id=1, request_event_id=request_id,
            request_fingerprint=request_fingerprint, observe_snapshot=observe, deliver_decision=deliver,
            confirm_identity=lambda **kw: confirmation.confirm_inventory_approval_identity(_INTENT, **kw),
        )
        observed, expiry, _ = authority.observe(**args)
        assert observed.actor_id == 1 and expiry > datetime.now(UTC)
        with pytest.raises(ActionProofDenied):
            authority.observe(**(args | {"checker_id": 2}))
        assert not delivered
        next_step = now + timedelta(seconds=31)

        class StepClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return next_step if tz is not None else next_step.replace(tzinfo=None)

        monkeypatch.setattr(mfa, "datetime", StepClock)
        code = mfa._totp(secret).generate(int(next_step.timestamp())).decode()
        from dataclasses import replace

        def drifted(**identity):
            binding, expiry, snapshot = observe(**identity)
            return replace(binding, intent_digest="0" * 64), expiry, snapshot

        with pytest.raises(ActionProofDenied):
            replace(authority, observe_snapshot=drifted).confirm(**args, password=password, totp_code=code)
        assert AuthenticationActionProof.query.count() == 0
        db.session.rollback()
        proof = authority.confirm(**args, password=password, totp_code=code)
        assert AuthenticationActionProof.query.one().consumed_at is None
        assert AuditEvent.query.count() == 1
        db.session.rollback()
        assert not delivered
        authority.approve(**args, proof_handle=proof)
        assert len(delivered) == 1 and delivered[0] > request_id
        with pytest.raises((ActionProofDenied, service.InventoryPublicationReviewDenied)):
            authority.approve(**args, proof_handle=proof)
        assert len(delivered) == 1
        assert AuthenticationActionProof.query.one().consumed_at is not None
        assert AuditEvent.query.count() == 2
        assert db.session.get(User, 1).auth_session_version == 9
        db.session.rollback()


def test_pending_service_deadline_reads_exact_committed_event_without_writes(review_store):
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import (
        PendingReviewerRequest,
        observe_pending_review_expiry,
    )

    app, fingerprint, request_id = review_store
    record = AuditEvent.query.one().metadata_json
    expires = datetime.fromisoformat(record['expires_at'])
    db.session.rollback()
    pending = PendingReviewerRequest(_INTENT, 2, 1, request_id, fingerprint)
    now = datetime.now(UTC)
    assert observe_pending_review_expiry(app, pending, now=now) == expires
    from dataclasses import replace

    with pytest.raises(ValueError):
        observe_pending_review_expiry(app, replace(pending, request_event_id=request_id + 1), now=now)
    with pytest.raises(ValueError):
        observe_pending_review_expiry(app, pending, now=expires)
    assert AuditEvent.query.count() == 1 and AuthenticationActionProof.query.count() == 0


@pytest.mark.parametrize('case', ['expired_unused', 'live_unused', 'expired_consumed'])
def test_recovery_keeps_proof_evidence_in_disposable_postgresql(review_store, case):
    from psycopg2 import sql

    from scripts.devcontainer.inventory_editor_material import _require_no_usable_or_consumed_review_proof

    _, _, _ = review_store
    now = datetime.now(UTC)
    issued = now - timedelta(minutes=4)
    expiry = now + timedelta(minutes=1) if case == 'live_unused' else now - timedelta(minutes=2)
    consumed = now - timedelta(minutes=3) if case == 'expired_consumed' else None
    db.session.rollback()
    # Public relation name is the installed recovery contract. Project the
    # disposable fixture schema as a transactional view, then roll back all
    # fixture proof/view writes. No runtime connection or real proof material.
    with db.engine.connect() as conn:
        transaction = conn.begin()
        try:
            schema = conn.scalar(text('SELECT current_schema()'))
            assert schema.startswith('qa_review_5257_')
            assert conn.scalar(text('SELECT current_database()')) == 'kaori_test'
            cursor = conn.connection.cursor()
            cursor.execute(sql.SQL('CREATE VIEW public.authentication_action_proofs AS SELECT * FROM {}.authentication_action_proofs').format(sql.Identifier(schema)))
            cursor.execute('''INSERT INTO authentication_action_proofs
                (token_digest,user_id,session_generation,purpose,intent_digest,issued_at,expires_at,consumed_at)
                VALUES (%s,1,8,'inventory_review_decision',%s,%s,%s,%s)''',
                ('a'*64, 'b'*64, issued, expiry, consumed))
            args = dict(checker_id=1, requested=now-timedelta(minutes=15), now=now, denied='recovery denied')
            if case == 'expired_unused':
                _require_no_usable_or_consumed_review_proof(cursor, **args)
            else:
                with pytest.raises(ValueError, match='recovery denied'):
                    _require_no_usable_or_consumed_review_proof(cursor, **args)
            cursor.execute('SELECT issued_at, expires_at, consumed_at FROM authentication_action_proofs')
            assert cursor.fetchall() == [(issued, expiry, consumed)]
        finally:
            transaction.rollback()


@pytest.mark.parametrize('case', ['complete', 'missing_parser', 'duplicate_write', 'wrong_snapshot'])
def test_completed_publication_retirement_real_postgres(case):
    """Exercise exact historical proof + JSONB audit queries on a separate disposable DB."""
    import hashlib
    from contextlib import closing
    from uuid import NAMESPACE_OID, uuid5

    import psycopg2
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from psycopg2 import sql
    from psycopg2.extras import Json

    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation.kubernetes.editor_inventory_publish_authority import editor_publication_binding
    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import (
        PublicationDispatch,
        PublicationIntent,
        PublisherScope,
    )
    from app.infrastructure_automation.kubernetes.inventory_publication_review import make_inventory_publication_request
    from app.infrastructure_automation.kubernetes.source_policy import ANSIBLE_CORE_VERSION
    from scripts.devcontainer.inventory_editor_material import verify_completed_committed_publication
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    if (os.environ.get('APP_ENV') != 'testing' or os.environ.get('TEST_DATABASE_URL') != _DSN
            or os.environ.get('DATABASE_URL') != _DSN):
        pytest.skip('requires the dedicated loopback PostgreSQL test fixture, never the KAORI runtime DB')
    name = f'qa_terminal_5257_{uuid4().hex}'
    from sqlalchemy.engine import make_url

    target = make_url(_DSN).set(database=name).render_as_string(hide_password=False)
    with closing(psycopg2.connect(_DSN, connect_timeout=5)) as admin:
        admin.autocommit = True
        with admin.cursor() as cursor:
            cursor.execute('SELECT current_database()')
            assert cursor.fetchone() == ('kaori_test',)
            cursor.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        try:
            with closing(psycopg2.connect(target, connect_timeout=5)) as owner:
                with owner, owner.cursor() as cursor:
                    cursor.execute('SELECT current_database()')
                    assert cursor.fetchone() == (name,)
                    cursor.execute("""
                        CREATE TABLE public.audit_events (id bigint, actor_user_id bigint, action text,
                            target_type text, target_id text, metadata_json jsonb);
                        CREATE TABLE public.users (id integer, role_id integer, auth_source text,
                            is_super_admin boolean, is_active boolean, deleted_at timestamptz);
                        CREATE TABLE public.authentication_action_proofs (user_id bigint, purpose text,
                            intent_digest text, issued_at timestamptz, expires_at timestamptz,
                            consumed_at timestamptz, cancelled_at timestamptz);
                        CREATE TABLE public.integration_instances (id bigint, metadata_json jsonb);
                        CREATE TABLE public.notifications (event_type text, status text, created_at timestamptz,
                            metadata_json jsonb)
                    """)
                    scope = PublisherScope(_INTENT.cluster_id, _INTENT.connection_id, _INTENT.provider_id, 1000, 1201)
                    now = datetime.now(UTC)
                    requested = now - timedelta(minutes=3)
                    approved = requested + timedelta(minutes=1)
                    request = make_inventory_publication_request(_REF, requester_id=2, now=requested)
                    pending = PendingReviewerRequest(_INTENT, 2, 1, 41, request.fingerprint)
                    record = {'state': 'pending', 'requester_id': 2, 'assigned_reviewer_id': 1,
                              'request_fingerprint': request.fingerprint, 'inventory_fingerprint': _REF.fingerprint,
                              'pod_cidr': _INTENT.pod_cidr, 'service_cidr': _INTENT.service_cidr,
                              'requester_access': [2, 'database', False], 'reviewer_access': [1, 'database', True],
                              'requested_at': requested.isoformat(), 'expires_at': request.expires_at.isoformat(),
                              'publication_authorized': False, 'execution_authorized': False}
                    review = dict(record, state='reviewed', reviewer_id=1, request_event_id=41,
                                  reviewed_at=approved.isoformat())
                    for event, maker, action, metadata in (
                        (41, 2, 'automation.inventory.publication_requested', record),
                        (42, 1, 'automation.inventory.publication_reviewed', review),
                    ):
                        cursor.execute('INSERT INTO public.audit_events VALUES (%s,%s,%s,%s,%s,%s)',
                                       (event, maker, action, 'automation_inventory_publication_review',
                                        str(scope.connection), Json(metadata)))
                    cursor.execute("INSERT INTO public.users VALUES (1,1,'database',true,true,NULL),"
                                   "(2,2,'database',false,true,NULL)")
                    proof = hashlib.sha256(canonical_statement({
                        'purpose': 'kaori.inventory_review_decision.v1', 'action': 'approve',
                        'connection': scope.connection, 'provider': scope.provider_id, 'provider_key': 'openbao',
                        'cluster': scope.cluster, 'mount': _INTENT.mount, 'request_event': 41,
                        'request_fingerprint': request.fingerprint, 'snapshot_fingerprint': _REF.fingerprint,
                    })).hexdigest()
                    cursor.execute('INSERT INTO public.authentication_action_proofs VALUES (%s,%s,%s,%s,%s,%s,NULL)',
                                   (1, 'inventory_review_decision', proof, approved - timedelta(seconds=5),
                                    approved + timedelta(seconds=30), approved))
                    operation = str(uuid5(NAMESPACE_OID, f'kaori:inventory:{scope.cluster}:{scope.connection}:42'))
                    binding = PublicationIntent(operation, PublicationDispatch(scope, 2, 42),
                                                _REF.fingerprint, request.expires_at)
                    expires = approved + timedelta(minutes=2)
                    key = Ed25519PrivateKey.generate()
                    payload = dict(editor_publication_binding(binding), issued_at=approved.isoformat(),
                                   expires_at=expires.isoformat())
                    grant = canonical_statement({'payload': payload,
                        'signature': key.sign(canonical_statement(payload)).hex()})
                    observed = approved + timedelta(seconds=1)
                    receipt = {'schema_version': 1, 'version': 1, 'provider_id': scope.provider_id,
                               'provider_key': 'openbao', 'cluster_id': scope.cluster, 'mount': _INTENT.mount,
                               'fingerprint': 'b' * 64 if case == 'wrong_snapshot' else _REF.fingerprint,
                               'pod_cidr': _INTENT.pod_cidr, 'service_cidr': _INTENT.service_cidr,
                               'source_repository': 'owner/operations', 'source_sha': 'a' * 40,
                               'host_registry_fingerprint': 'c' * 64,
                               'provider_origin_sha256': hashlib.sha256(b'https://secret-store:8200').hexdigest(),
                               'observed_at': observed.isoformat(), 'execution_authorized': False,
                               'ansible_inventory_parser': 'verified', 'ansible_core_version': ANSIBLE_CORE_VERSION}
                    cursor.execute('INSERT INTO public.integration_instances VALUES (%s,%s)',
                                   (scope.connection, Json({'local_inventory_store_receipt': receipt})))
                    common = {'integration_instance_id': scope.connection, 'fingerprint': _REF.fingerprint}
                    for _ in range(2 if case == 'duplicate_write' else 1):
                        cursor.execute('INSERT INTO public.notifications VALUES (%s,%s,%s,%s)',
                                       ('automation_local_inventory_store_observed', 'success', observed,
                                        Json(dict(common, provider_id=scope.provider_id, version=1,
                                                  publish_requested=True))))
                    if case != 'missing_parser':
                        cursor.execute('INSERT INTO public.notifications VALUES (%s,%s,%s,%s)',
                                       ('automation_local_inventory_parser_verified', 'success',
                                        observed + timedelta(seconds=1),
                                        Json(dict(common, execution_authorized=False))))
                owner.set_session(readonly=True)
                with owner, owner.cursor() as cursor:
                    args = dict(scope=scope, previous=pending, grant=grant,
                                pin=key.public_key().public_bytes_raw().hex().encode(), now=now)
                    if case == 'complete':
                        assert verify_completed_committed_publication(cursor, **args) == 42
                    else:
                        with pytest.raises(ValueError):
                            verify_completed_committed_publication(cursor, **args)
        finally:
            with admin.cursor() as cursor:
                cursor.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))
