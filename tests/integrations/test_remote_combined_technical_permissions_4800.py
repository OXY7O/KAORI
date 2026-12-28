"""Actual PostgreSQL maker/checker membership locks, no synthetic permission bypass."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.infrastructure_automation import remote_combined_technical_request as request
from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION


def test_combined_checker_exact_active_membership_locks():
    if os.getenv('KAORI_QA_POSTGRES_RESULT_ATTEMPT') != '1':
        pytest.skip('Requires disposable PostgreSQL CI fixture')
    from app import create_app
    from app.extensions.db import db
    from app.models.rbac import Permission, Role, RolePermission
    from app.models.user import User

    app = create_app('testing')
    with app.app_context():
        session = db.session()
        assert db.engine.dialect.name == 'postgresql'
        key = uuid4().hex
        maker_keys = {
            'integrations.manage',
            'inventory.view',
            'jobs.execute',
            'secrets_pki.view',
            CREDENTIAL_USE_PERMISSION,
        }
        checker_keys = {'integrations.manage', 'inventory.view', 'secrets_pki.view', 'roles.manage', 'users.manage'}
        with session.begin():
            maker_role = Role(name='maker-' + key, display_name='Fixture Maker')
            checker_role = Role(name='checker-' + key, display_name='Fixture Checker')
            session.add_all((maker_role, checker_role))
            permissions = {}
            for value in sorted(maker_keys | checker_keys):
                permission = session.query(Permission).filter_by(key=value).one_or_none()
                if permission is None:
                    permission = Permission(key=value, module=value.split('.')[0], action=value.split('.')[1])
                    session.add(permission)
                permissions[value] = permission
            session.flush()
            session.add_all(RolePermission(role=maker_role, permission=permissions[value]) for value in maker_keys)
            session.add_all(RolePermission(role=checker_role, permission=permissions[value]) for value in checker_keys)
            maker = User(username='qa-maker-' + key, email='maker-' + key + '@example.invalid', role_id=maker_role.id)
            checker = User(
                username='qa-checker-' + key,
                email='checker-' + key + '@example.invalid',
                role_id=checker_role.id,
                is_super_admin=True,
                auth_source='database',
            )
            session.add_all((maker, checker))
            session.flush()
            maker_id, checker_id, role_id = maker.id, checker.id, checker_role.id
        with session.begin():
            assert request._eligible_maker(maker_id)
            assert not request._eligible_maker(checker_id)
            assert request._eligible_checker(checker_id)
            assert not request._eligible_checker(maker_id)
            # Non-admin permission membership is part of the same lock
            # boundary: a concurrent revocation must wait for this decision.
            with db.engine.connect() as other:
                with pytest.raises(OperationalError) as error:
                    with other.begin():
                        other.execute(text("SET LOCAL lock_timeout = '100ms'"))
                        other.execute(
                            text(
                                'DELETE FROM role_permissions WHERE role_id=:role AND permission_id='
                                "(SELECT id FROM permissions WHERE key='secrets_pki.view')"
                            ),
                            {'role': role_id},
                        )
                assert getattr(error.value.orig, 'pgcode', None) == '55P03'
        with session.begin():
            membership = (
                session.query(RolePermission)
                .join(Permission)
                .filter(RolePermission.role_id == role_id, Permission.key == 'secrets_pki.view')
                .one()
            )
            session.delete(membership)
        with session.begin():
            assert not request._eligible_checker(checker_id)
