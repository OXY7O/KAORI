"""Test interruption of management recovery using only a disposable local transaction."""

from asyncio import CancelledError
from unittest.mock import Mock

import pytest
from cryptography.fernet import Fernet
from flask import Flask
from sqlalchemy import func, select

from app.access.authentication import break_glass
from app.access.authentication.mfa import service as mfa
from app.extensions.db import db
from app.models.authentication_security import AuthenticationMfaFactor, AuthenticationSecurityPolicy
from app.models.notification import Notification
from app.models.rbac import Role
from app.models.user import User


@pytest.mark.parametrize('control', ('bot', 'login'))
def test_interrupted_recovery_preserves_policy_factor_and_audit(monkeypatch: pytest.MonkeyPatch, control: str) -> None:
    app = Flask(__name__)
    app.config.update(
        SQLALCHEMY_DATABASE_URI='sqlite://',
        AUTH_BREAK_GLASS_RECOVERY_ALLOWED=True,
        INTEGRATION_CREDENTIAL_KEY=Fernet.generate_key().decode('ascii'),
    )
    db.init_app(app)
    with app.app_context():
        metadata = db.Model.metadata
        metadata.create_all(
            db.engine,
            tables=[
                metadata.tables[name]
                for name in (
                    'roles',
                    'permissions',
                    'role_permissions',
                    'users',
                    'identity_providers',
                    'external_identity_links',
                    'authentication_security_policies',
                    'authentication_mfa_factors',
                    'notifications',
                )
            ],
        )
        role = Role()
        role.name = 'fixture'
        role.display_name = 'Fixture'
        actor = User()
        actor.id = 42
        actor.username = 'fixture-admin'
        actor.email = 'fixture@example.invalid'
        actor.role_record = role
        actor.auth_source = 'database'
        actor.account_is_active = True
        actor.is_super_admin = True
        actor.auth_session_version = 7
        actor.password_hash = 'fixture'
        factor = AuthenticationMfaFactor()
        factor.user_id = actor.id
        factor.enabled = True
        factor.totp_secret = 'fixture-seed'
        factor.last_accepted_step = 1
        policy = AuthenticationSecurityPolicy(id=1, bot_mode='always', lockout_mode='enforced', lockout_revision=7)
        db.session.add_all([role, actor, factor, policy])
        db.session.commit()
        session = db.session()
        interrupted = CancelledError('synthetic interruption before commit')
        monkeypatch.setattr(break_glass, 'require_personal_factor_assurance', Mock())
        monkeypatch.setattr(mfa, '_accepted_step', Mock(return_value=2))

        def interrupt_commit() -> None:
            session.flush()
            row = session.execute(
                select(policy.__class__.bot_mode, policy.__class__.lockout_mode, policy.__class__.lockout_revision)
            ).one()
            assert tuple(row) == (('disabled', 'enforced', 7) if control == 'bot' else ('always', 'disabled', 8))
            assert factor.last_accepted_step == 2
            assert session.scalar(select(func.count()).select_from(Notification)) == 2
            raise interrupted

        monkeypatch.setattr(session, 'commit', interrupt_commit)
        kwargs = dict(
            username='fixture-admin',
            operator='operator-42',
            ticket='INC-123',
            reason='Synthetic fixture event',
            password='fixture',
            code='fixture',
        )
        with pytest.raises(CancelledError) as raised:
            if control == 'bot':
                break_glass.recover_bot_protection(**kwargs, acknowledged=True)
            else:
                break_glass.recover_login_protection(**kwargs, acknowledged=True, expected_revision=7)
        assert raised.value is interrupted
        assert not session.in_transaction()
        assert (policy.bot_mode, policy.lockout_mode, policy.lockout_revision) == ('always', 'enforced', 7)
        assert factor.last_accepted_step == 1
        assert session.scalar(select(func.count()).select_from(Notification)) == 0
