"""Atomic issuer bootstrap writer against an explicitly isolated PostgreSQL schema."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app.access.rbac.defaults import DEFAULT_ROLE_PERMISSIONS
from app.access.rbac.service import expand_permission_keys
from app.extensions.db import db
from app.models.audit import AuditEvent
from app.models.openbao import OpenBaoInstance
from app.models.rbac import Permission, Role, RolePermission
from app.models.user import User
from app.secrets_pki import issuer_access_bootstrap as bootstrap
from app.secrets_pki import issuer_access_writer as writer
from app.secrets_pki import issuer_authority
from tests.integrations.test_issuer_lifecycle_postgresql_5245 import _envelope
from tests.integrations.test_issuer_lifecycle_postgresql_5245 import issuer_store as issuer_store


@pytest.fixture
def initial_access(issuer_store, monkeypatch):
    app, engine, scope, files = issuer_store
    AuditEvent.__table__.create(engine)
    with app.app_context():
        db.session.execute(text("SELECT setval(pg_get_serial_sequence('roles','id'), (SELECT max(id) FROM roles))"))
        db.session.execute(
            text("SELECT setval(pg_get_serial_sequence('permissions','id'), (SELECT max(id) FROM permissions))")
        )
        base = expand_permission_keys(DEFAULT_ROLE_PERMISSIONS['admin'])
        existing = {p.key: p for p in db.session.scalars(select(Permission))}
        for key in sorted(base - existing.keys()):
            permission = Permission(key=key, module=key.split('.')[0], action=key.split('.')[1])
            db.session.add(permission)
        # Fixture setup only; preserve a shared baseline role for both principals.
        db.session.flush()
        all_permissions = {p.key: p.id for p in db.session.scalars(select(Permission))}
        for key in base:
            row = db.session.scalar(
                select(RolePermission).where(
                    RolePermission.role_id == 2, RolePermission.permission_id == all_permissions[key]
                )
            )
            if row is None:
                db.session.add(RolePermission(role_id=2, permission_id=all_permissions[key]))
        for actor in (1, 2):
            user = db.session.get(User, actor)
            user.role_id = 2
            user.is_super_admin = actor == 2
        source = db.session.scalar(select(OpenBaoInstance))
        source.ownership = 'internal'
        source.internal_slot = 'bundled'
        source.endpoint = 'https://secret-store:8200'
        db.session.commit()
        monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_PROVIDER', 'openbao')
        monkeypatch.setenv('KAORI_INTERNAL_SECRET_STORE_ENDPOINT', 'https://secret-store:8200')
        import json

        body = json.loads(files[f'deployment-{scope.deployment_ref}.json'])['payload']
        transit = issuer_authority.TransitIssuerBinding(**(body['transit'] | {'endpoint': 'https://secret-store:8200'}))
        scope = replace(scope, deployment_ref=issuer_authority.deployment_identity_ref(scope, transit))
        files[f'deployment-{scope.deployment_ref}.json'] = _envelope(
            body | {'scope': asdict(scope), 'transit': asdict(transit)}
        )
        plan = bootstrap.prepare_initial_issuer_access_plan(scope.deployment_ref)
        db.session.rollback()
        now = datetime.now(UTC)
        statement = {
            'schema': bootstrap._PURPOSE,
            'state': 'active',
            'plan_sha256': plan.authorization_digest,
            'deployment_ref': plan.deployment_ref,
            'deployment_evidence_ref': plan.deployment_evidence_ref,
            'issued_at': (now - timedelta(seconds=1)).isoformat(),
            'expires_at': (now + timedelta(minutes=2)).isoformat(),
            'nonce': 'd' * 64,
        }
        monkeypatch.setattr(writer, '_read_operator_authority', lambda *_: (files['root.pub'], _envelope(statement)))
        yield scope, plan, statement, base


def test_atomic_exact_roles_replay(initial_access):
    scope, plan, statement, base = initial_access
    assert writer.assign_initial_issuer_access(scope.deployment_ref, plan.authorization_digest, 'd' * 64) == 2
    for actor, extra in ((1, {bootstrap.REQUEST}), (2, {bootstrap.APPROVE, bootstrap.REVOKE})):
        user = db.session.get(User, actor)
        assert user.role_record.permission_keys() == base | extra
        assert not user.role_record.is_system
        assert user.auth_session_version == 2
    assert db.session.get(Role, 2).permission_keys() == base
    assert db.session.get(User, 3).role_id == 2
    assert (
        len(
            db.session.scalars(
                select(AuditEvent).where(AuditEvent.action == 'access.initial_issuer_role_assignment')
            ).all()
        )
        == 2
    )
    assert not bootstrap.prepare_initial_issuer_access_plan(scope.deployment_ref).assignments
    db.session.rollback()
    with pytest.raises(bootstrap.IssuerAccessBootstrapDenied):
        writer.assign_initial_issuer_access(scope.deployment_ref, plan.authorization_digest, 'd' * 64)
    statement['nonce'] = 'e' * 64
    with pytest.raises(bootstrap.IssuerAccessBootstrapDenied):
        writer.assign_initial_issuer_access(scope.deployment_ref, plan.authorization_digest, 'e' * 64)


@pytest.mark.parametrize('failure', ['expiry', 'wrong_scope', 'wrong_nonce', 'changed_role', 'rollback'])
def test_atomic_failure_no_assignments(initial_access, monkeypatch, failure):
    scope, plan, statement, base = initial_access
    if failure == 'expiry':
        statement['expires_at'] = datetime.now(UTC).isoformat()
    elif failure == 'wrong_scope':
        statement['deployment_ref'] = 'f' * 64
    elif failure == 'wrong_nonce':
        statement['nonce'] = 'e' * 64
    elif failure == 'changed_role':
        user = db.session.get(User, 1)
        user.auth_session_version += 1
        db.session.commit()
    else:
        original = writer._stage_assignment

        def failure_after_stage(item, digest):
            result = original(item, digest)
            if item.principal.super_admin:
                raise bootstrap.IssuerAccessBootstrapDenied('fixture failure')
            return result

        monkeypatch.setattr(writer, '_stage_assignment', failure_after_stage)
    with pytest.raises(bootstrap.IssuerAccessBootstrapDenied):
        writer.assign_initial_issuer_access(scope.deployment_ref, plan.authorization_digest, 'd' * 64)
    assert [db.session.get(User, actor).role_id for actor in (1, 2)] == [2, 2]
    assert len(db.session.scalars(select(Role)).all()) == 2
    assert not db.session.scalars(select(AuditEvent)).all()


def test_concurrent_same_plan_consumes_once(initial_access):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from flask import current_app

    scope, plan, _, _ = initial_access
    app = current_app._get_current_object()
    barrier = Barrier(2)

    def attempt():
        with app.app_context():
            barrier.wait(timeout=5)
            try:
                return writer.assign_initial_issuer_access(scope.deployment_ref, plan.authorization_digest, 'd' * 64)
            except bootstrap.IssuerAccessBootstrapDenied:
                return 'denied'
            finally:
                db.session.remove()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: attempt(), range(2)))
    assert sorted(map(str, results)) == ['2', 'denied']
    assert (
        len(
            db.session.scalars(
                select(AuditEvent).where(AuditEvent.action == 'access.initial_issuer_role_assignment')
            ).all()
        )
        == 2
    )


def test_metadata_only_native_initial_plan_matches_runtime_plan(initial_access, monkeypatch, tmp_path):
    from app.secrets_pki import issuer_setup_scope

    scope, plan, _, _ = initial_access
    monkeypatch.delenv('KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID', raising=False)
    monkeypatch.delenv('KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT', raising=False)
    monkeypatch.setenv('KAORI_DEV_VSCODE_NATIVE', '1')
    monkeypatch.setattr(issuer_setup_scope.Path, 'home', lambda: tmp_path)
    selector = tmp_path / '.config' / 'kaori' / 'issuer-setup-scope.json'
    selector.parent.mkdir(parents=True)
    selector.write_text('{"provider_id":1,"mount":"kv"}')
    selector.chmod(0o600)
    qualified = bootstrap.prepare_initial_issuer_access_plan(scope.deployment_ref)
    assert qualified.authorization_digest == plan.authorization_digest
    assert len(qualified.assignments) == 2
    db.session.rollback()
    selector.write_text('{"provider_id":1,"mount":"other"}')
    with pytest.raises(bootstrap.IssuerAccessBootstrapDenied):
        bootstrap.prepare_initial_issuer_access_plan(scope.deployment_ref)
