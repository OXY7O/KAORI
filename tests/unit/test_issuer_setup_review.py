"""Issuer setup review never confers issuer authority."""

import pytest

from app.infrastructure_automation.issuer_setup_review import next_review_status, next_setup_state


@pytest.mark.parametrize(
    ('action', 'state', 'actor', 'requester', 'reviewer', 'super_admin', 'receipt', 'expected'),
    [
        ('request', None, 2, 2, 1, False, False, 'pending'),
        ('request', 'pending', 2, 2, 1, False, False, None),
        ('approve', 'pending', 1, 2, 1, True, False, 'approved'),
        ('approve', 'pending', 1, 2, 1, False, False, None),
        ('approve', 'pending', 3, 2, 1, True, False, None),
        ('approve', 'pending', 2, 2, 2, True, False, None),
        ('approve', 'approved', 1, 2, 1, True, False, None),
        ('verify', 'approved', 1, 2, 1, True, False, None),
        ('verify', 'pending', 1, 2, 1, True, True, None),
        ('verify', 'approved', 1, 2, 1, True, True, 'verified'),
        ('verify', 'verified', 1, 2, 1, True, True, None),
    ],
)
def test_issuer_setup_review_is_separated_from_receipt_and_replay(
    action, state, actor, requester, reviewer, super_admin, receipt, expected
):
    assert next_setup_state(action, state, actor, requester, reviewer, super_admin, receipt) == expected


def test_setup_review_persists_private_inbox_notifications_without_granting_access(monkeypatch):
    from dataclasses import asdict, replace
    from datetime import UTC, datetime, timedelta
    from hashlib import sha256

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from flask import Blueprint, Flask
    from werkzeug.exceptions import Conflict, Forbidden

    from app.access.scope_policy import CredentialIssuerScope
    from app.common.credential_version_proof import canonical_statement
    from app.extensions.db import db
    from app.infrastructure_automation import issuer_setup_review as review
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
    from app.models.audit import AuditEvent
    from app.models.integration import IntegrationInstance
    from app.models.notification import Notification
    from app.models.rbac import Permission, Role, RolePermission
    from app.models.user import User
    from app.platform_operations.notifications.presentation import _serialize_notification
    from app.platform_operations.notifications.queries import _work_inbox_query
    from app.secrets_pki import issuer_authority, issuer_web

    web = Flask(__name__)
    web.config.update(SQLALCHEMY_DATABASE_URI='sqlite://', TESTING=True)
    db.init_app(web)
    web.extensions['kaori_issuer_setup_notification_status'] = review.project_setup_review_notification
    parent = Blueprint('platform_operations', __name__)
    workspace = Blueprint('infrastructure_automation', __name__)
    workspace.add_url_rule('/', 'index', lambda: '')
    parent.register_blueprint(workspace)
    web.register_blueprint(parent)
    # Real persistence and recipient query; this fixture does not exercise PostgreSQL locking.
    monkeypatch.setattr(review, '_require_postgresql', lambda: None)
    files = {}
    monkeypatch.setattr(issuer_authority, '_read_authority_file', files.get)
    with web.test_request_context('/'):
        db.metadata.create_all(
            db.engine,
            tables=[
                model.__table__
                for model in (Role, Permission, RolePermission, User, AuditEvent, IntegrationInstance, Notification)
            ]
            + [db.metadata.tables[name] for name in ('identity_providers', 'external_identity_links')],
        )
        db.session.add_all(
            [
                Role(id=4, name='test_operator', display_name='Operator'),
                Permission(id=5, key='integrations.manage', module='integrations', action='manage'),
                User(id=1, username='checker', email='checker@fixture.invalid', is_super_admin=True),
                IntegrationInstance(
                    id=4,
                    integration_type='configuration_automation',
                    provider_key='ansible',
                    adapter_key='ansible_fixture',
                    name='fixture',
                    environment='development',
                    enabled=False,
                    lifecycle_status='active',
                    health_status='connected',
                    readiness_status='degraded',
                ),
            ]
        )
        db.session.flush()
        db.session.add_all(
            [
                RolePermission(role_id=4, permission_id=5),
                User(id=2, username='maker', email='maker@fixture.invalid', role_id=4),
            ]
        )
        db.session.commit()
        root, issuer, wrong_signer = (Ed25519PrivateKey.generate() for _ in range(3))
        key_digest = sha256(issuer.public_key().public_bytes_raw()).hexdigest()
        transit = TransitIssuerBinding(
            'openbao', 'https://fixture.invalid:8200', 'fixture-cluster', '', 'transit', 'issuer', 1, key_digest
        )
        scope = CredentialIssuerScope(8, 'openbao', '', 'fixture', '')
        scope = replace(scope, deployment_ref=issuer_authority.deployment_identity_ref(scope, transit))
        files['root.pub'] = root.public_key().public_bytes_raw().hex().encode('ascii')
        monkeypatch.setattr(issuer_web, 'local_issuer_setup_review_scope', lambda: scope)

        def signed_receipt(owner, checker, signer=root):
            now = datetime.now(UTC)
            payload = {
                'schema': 'kaori.secrets.issuer_deployment.v1',
                'state': 'active',
                'scope': asdict(scope),
                'transit': asdict(transit),
                'key_sha256': key_digest,
                'source_owner_id': owner,
                'checker_id': checker,
                'issued_at': (now - timedelta(seconds=5)).isoformat(),
                'expires_at': (now + timedelta(minutes=1)).isoformat(),
            }
            files[f'deployment-{scope.deployment_ref}.json'] = canonical_statement(
                {
                    'payload': payload,
                    'signature': signer.sign(canonical_statement(payload)).hex(),
                }
            )

        def record(action, actor, revision):
            return review.record_setup_review(
                connection_id=4, scope=scope, actor_id=actor, action=action, revision=revision
            )

        pending = record('request', 2, 0)
        assert pending['state'] == 'pending' and not pending['can_approve']
        assert [n.event_type for n in _work_inbox_query(1).all()] == ['automation_issuer_setup_pending']
        assert not _work_inbox_query(2).all()
        # Exercise a real pre-fix request, which stored a fourth cookie generation field.
        legacy = db.session.get(AuditEvent, pending['revision'])
        legacy.metadata_json = {
            **legacy.metadata_json,
            'requester_access': [
                *legacy.metadata_json['requester_access'],
                db.session.get(User, 2).auth_session_version,
            ],
            'reviewer_access': [*legacy.metadata_json['reviewer_access'], db.session.get(User, 1).auth_session_version],
        }
        db.session.commit()
        # A normal sign-out/next sign-in rotates cookie generations but does not change authorization.
        for actor_id in (1, 2):
            account = db.session.get(User, actor_id)
            account.auth_session_version += 1
        db.session.commit()
        view = review.setup_review_posture(db.session.get(IntegrationInstance, 4), scope, db.session.get(User, 1))
        assert view['state'] == 'pending' and view['can_approve']
        inbox_item = _work_inbox_query(1).one()
        assert _serialize_notification(inbox_item, include_metadata=False)['action_url']
        event = db.session.get(AuditEvent, pending['revision'])
        saved = dict(event.metadata_json)
        event.metadata_json = saved | {'expires_at': datetime.now(UTC).isoformat()}
        db.session.commit()
        item = _serialize_notification(inbox_item, include_metadata=False)
        assert item['title'] == 'OpenBao setup request expired' and item['action_url'] is None
        with pytest.raises(Conflict):
            record('approve', 1, pending['revision'])
        db.session.rollback()
        event.metadata_json = saved
        db.session.commit()
        reviewer = db.session.get(User, 1)
        reviewer.is_super_admin = False
        db.session.commit()
        item = _serialize_notification(inbox_item, include_metadata=False)
        assert item['title'] == 'OpenBao setup access changed' and item['action_url'] is None
        with pytest.raises(Forbidden):
            record('approve', 1, pending['revision'])
        db.session.rollback()
        reviewer.is_super_admin = True
        db.session.commit()
        with pytest.raises(Forbidden):
            record('approve', 2, pending['revision'])
        db.session.rollback()
        approved = record('approve', 1, pending['revision'])
        assert approved['state'] == 'approved'
        with pytest.raises(Conflict):
            record('verify', 1, approved['revision'])
        db.session.rollback()
        assert [n.event_type for n in _work_inbox_query(2).all()] == ['automation_issuer_setup_approved']
        for owner, checker, signer in ((3, 1, root), (2, 3, root), (2, 1, wrong_signer)):
            signed_receipt(owner, checker, signer)
            assert not review.setup_review_posture(
                db.session.get(IntegrationInstance, 4), scope, db.session.get(User, 2)
            )['receipt_verified']
            with pytest.raises(Conflict):
                record('verify', 1, approved['revision'])
            db.session.rollback()
            assert [n.event_type for n in _work_inbox_query(2).all()] == ['automation_issuer_setup_approved']
        signed_receipt(2, 1)
        assert review.setup_review_posture(db.session.get(IntegrationInstance, 4), scope, db.session.get(User, 2))[
            'receipt_verified'
        ]
        assert record('verify', 1, approved['revision'])['state'] == 'verified'
        assert {n.event_type for n in _work_inbox_query(2).all()} == {
            'automation_issuer_setup_approved',
            'automation_issuer_setup_verified',
        }
        receipt_path = f'deployment-{scope.deployment_ref}.json'
        del files[receipt_path]
        verified_notice = _work_inbox_query(2).filter_by(event_type='automation_issuer_setup_verified').one()
        assert (
            _serialize_notification(verified_notice, include_metadata=False)['title']
            == 'OpenBao deployment receipt no longer current'
        )
        maker = db.session.get(User, 2)
        fresh_request = review.setup_review_posture(db.session.get(IntegrationInstance, 4), scope, maker)
        assert fresh_request['state'] == 'receipt_expired' and fresh_request['can_request']
        assert AuditEvent.query.count() == 3
        assert not db.session.get(IntegrationInstance, 4).enabled
        next_pending = record('request', 2, fresh_request['revision'])
        db.session.add(
            AuditEvent(
                action='user.updated',
                target_type='user',
                target_id='1',
                summary='Reviewer role was changed and restored.',
            )
        )
        db.session.commit()
        assert (
            review.setup_review_posture(db.session.get(IntegrationInstance, 4), scope, maker)['state']
            == 'access_changed'
        )
        with pytest.raises(Conflict):
            record('approve', 1, next_pending['revision'])
        db.session.rollback()
        old_item = _serialize_notification(inbox_item, include_metadata=False)
        assert old_item['title'] == 'OpenBao setup request superseded' and old_item['action_url'] is None


@pytest.mark.parametrize(
    ('state', 'advance', 'eligible', 'expected'),
    [
        ('pending', 0, True, 'pending'),
        ('pending', 86400, True, 'expired'),
        ('approved', 86400, True, 'expired'),
        ('pending', 0, False, 'access_changed'),
        ('approved', 0, False, 'access_changed'),
    ],
)
def test_request_deadline_same_for_pending_and_approved(state, advance, eligible, expected):
    from datetime import UTC, datetime, timedelta

    start = datetime(2026, 12, 18, 0, tzinfo=UTC)
    record = {'state': state, 'expires_at': (start + timedelta(days=1)).isoformat()}
    assert next_review_status(record, now=start + timedelta(seconds=advance), actors_eligible=eligible) == expected


def test_fresh_native_setup_selects_only_bundled_openbao_without_file(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from app.secrets_pki import issuer_setup_scope, issuer_web

    monkeypatch.setattr(issuer_setup_scope.Path, 'home', lambda: tmp_path)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_DEV_VSCODE_NATIVE', '1')
    session = Mock()
    session.scalar.return_value = 11
    monkeypatch.setattr(issuer_web.db, 'session', session)
    read = Mock(return_value='qualified-bundled-scope')
    monkeypatch.setattr(issuer_web, '_read_configured_deployment', read)
    assert issuer_web._native_setup_deployment() == 'qualified-bundled-scope'
    read.assert_called_once_with('11', 'kaori-automation', 'development', native_setup=True)
    params = session.scalar.call_args.args[0].compile().params
    assert set(params.values()) == {'internal', 'bundled'}
    read.reset_mock()
    session.scalar.reset_mock()
    selector = tmp_path / '.config' / 'kaori' / 'issuer-setup-scope.json'
    selector.parent.mkdir(parents=True)
    selector.write_text('{}')
    selector.chmod(0o600)
    assert issuer_web._native_setup_deployment() is None
    session.scalar.assert_not_called()
    read.assert_not_called()
