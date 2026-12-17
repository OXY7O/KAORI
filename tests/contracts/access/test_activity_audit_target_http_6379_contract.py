"""Audit detail GET against synthetic committed Notification evidence."""

from html import unescape
from re import search

import pytest
from flask import url_for
from flask_login import UserMixin
from jinja2 import ChoiceLoader, DictLoader

from app import create_app
from app.config.testing import TestingConfig
from app.extensions.db import db
from app.models.notification import Notification


class _Auditor(UserMixin):
    id = 73

    can_view = True

    def has_permission(self, code):
        return self.can_view and code == 'activity_audit.view'


@pytest.mark.parametrize(
    ('event', 'metadata', 'message', 'expected_name', 'trace'),
    [
        (
            'automation_host_registered',
            {'host_id': 'lab-host-17', 'host_name': 'Lab control'},
            '',
            'Lab control',
            'lab-host-17',
        ),
        ('automation_host_registered', {'host_id': 'lab-host-17'}, '', 'Host name not recorded', 'lab-host-17'),
        (
            'kubernetes_capability_validation_queued',
            {'cluster_id': 'cluster-lab-17'},
            'KAORI queued full capability validation for Lab K8s.',
            'Lab K8s',
            'cluster-lab-17',
        ),
        (
            'kubernetes_capability_validation_queued',
            {'cluster_id': 'cluster-lab-17'},
            'Historical request with no recorded name.',
            'Cluster name not recorded',
            'cluster-lab-17',
        ),
        (
            'container_orchestrator_full_validation_completed',
            {'integration_instance_id': 81, 'instance_name': 'Lab Kubernetes API'},
            '',
            'Lab Kubernetes API',
            '81',
        ),
    ],
)
def test_audit_detail_renders_committed_target_without_rewriting_row(
    monkeypatch, event, metadata, message, expected_name, trace
):
    monkeypatch.setattr(TestingConfig, 'SQLALCHEMY_DATABASE_URI', 'sqlite://')
    if hasattr(TestingConfig, 'SQLALCHEMY_ENGINE_OPTIONS'):
        monkeypatch.setattr(TestingConfig, 'SQLALCHEMY_ENGINE_OPTIONS', {})
    app = create_app('testing')
    # Exercise the permission check, not the unrelated dashboard chrome on its error page.
    app.jinja_env.loader = ChoiceLoader([DictLoader({'errors/403.html': 'Forbidden'}), app.jinja_env.loader])
    auditor = _Auditor()
    monkeypatch.setattr(app.login_manager, '_user_callback', lambda _identifier: auditor)
    monkeypatch.setattr(app.login_manager, 'session_protection', None)
    persisted = {**metadata, 'feedback_delivery': 'audit_only'}
    with app.app_context():
        Notification.__table__.create(db.engine)
        db.session.add(
            Notification(
                id=17,
                event_type=event,
                title='Fixture activity title',
                message=message,
                metadata_json=persisted,
                actor_label='Fixture auditor',
                actor_snapshot_json={'type': 'user', 'role': 'Operator'},
            )
        )
        db.session.commit()
    with app.test_request_context():
        endpoint = url_for('access.activity_audit.detail', notification_id=17)
    with app.test_client() as client:
        with client.session_transaction() as session:
            session['_user_id'] = '73'
            session['_fresh'] = True
        response = client.get(endpoint)
        auditor.can_view = False
        denied = client.get(endpoint)
    assert denied.status_code == 403
    assert 'Fixture auditor' not in denied.get_data(as_text=True)
    assert response.status_code == 200
    assert 'no-store' in response.headers['Cache-Control']
    html = unescape(response.get_data(as_text=True))
    target = search(r'<dd data-activity-full-target-name[^>]*>([^<]+)</dd>', html)
    assert target and target[1].strip() == expected_name
    assert 'Trace References' in html
    assert f'title="{trace}"' in html
    assert 'Fixture auditor' in html
    assert 'Feedback Delivery' not in html
    assert 'audit_only' not in html
    with app.app_context():
        row = db.session.get(Notification, 17)
        assert row.metadata_json == persisted
        assert row.read_at is None
