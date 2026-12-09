"""Publication audit cleanup and one-shot handoff ordering without a live writer."""

from asyncio import CancelledError
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from flask import Flask
from werkzeug.datastructures import MultiDict

from app.extensions.db import db
from app.models.identity import ExternalIdentityLink, IdentityProvider
from app.models.notification import Notification
from app.models.rbac import Permission, Role, RolePermission
from app.models.user import User
from app.reports.storage import configuration_service as service


@pytest.mark.parametrize('outcome', ['cancelled_commit', 'published', 'writer_failure'])
def test_report_publication_audit_must_commit_before_handoff(monkeypatch, outcome):
    app = Flask(__name__)
    app.config.update(REPORT_STORAGE_BACKEND='local', SQLALCHEMY_DATABASE_URI='sqlite://')
    db.init_app(app)
    with app.app_context():
        db.Model.metadata.create_all(
            bind=db.engine,
            tables=[
                Role.__table__,
                Permission.__table__,
                RolePermission.__table__,
                User.__table__,
                IdentityProvider.__table__,
                ExternalIdentityLink.__table__,
                Notification.__table__,
            ],
        )
        session = db.session()
        role = Role(name='report-fixture-role', display_name='Report Fixture Role')
        session.add(role)
        session.flush()
        actor = User(
            id=7,
            username='report-test',
            email='report@example.test',
            role_id=role.id,
            account_is_active=True,
            auth_session_version=2,
        )
        session.add(actor)
        session.commit()
        monkeypatch.setattr(User, 'has_permission', lambda _user, key: key == 'reports.manage_storage')
        monkeypatch.setattr(service, 'validate_csrf', Mock())
        monkeypatch.setattr(service, 'require_personal_factor_assurance', Mock())
        approved = service.handoff.PublicationIntent(
            'fixture-operation', 'fixture-cluster', 7, 1000, 1001, datetime.now(UTC) + timedelta(minutes=1)
        )
        monkeypatch.setattr(service.handoff, 'intent', lambda: approved)
        monkeypatch.setattr(service.handoff, 'socket_ready', lambda _intent: True)
        interruption = CancelledError('synthetic interruption before audit commit')

        def stop_after_flush():
            session.flush()
            assert Notification.query.one().event_type == 'report_storage_publication'
            raise interruption

        def submit(intent, _payload):
            assert intent is approved
            assert not session.in_transaction()
            if outcome == 'writer_failure':
                raise OSError('synthetic writer failure')
            return True

        mocked_handoff = Mock(side_effect=submit)
        monkeypatch.setattr(service.handoff, 'submit', mocked_handoff)
        values = MultiDict(
            {
                'csrf_token': 'fixture',
                'current_password': 'fixture-password',
                'access_key_id': 'fake-id',
                'secret_access_key': 'fake-secret',
            }
        )

        def execute():
            return service.submit_report_credential_publication(
                actor_id=7, session_identifier='7:2', fresh=True, values=values
            )

        if outcome == 'cancelled_commit':
            monkeypatch.setattr(session, 'commit', stop_after_flush)
            with pytest.raises(CancelledError) as raised:
                execute()
            assert raised.value is interruption
            mocked_handoff.assert_not_called()
            assert not session.in_transaction()
            assert Notification.query.count() == 0
        else:
            assert execute() == (approved, outcome == 'published')
            mocked_handoff.assert_called_once()
            audit = Notification.query.one()
            assert audit.metadata_json['outcome'] == 'attempted'
            assert 'fake-secret' not in str(audit.metadata_json)
