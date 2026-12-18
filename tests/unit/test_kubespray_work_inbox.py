"""Kubespray Work Inbox uses one canonical Plan decision, like Tenant."""

from types import SimpleNamespace as Obj
from urllib.parse import parse_qs, urlsplit

import pytest
from flask import Flask

from app.infrastructure_automation.kubernetes import plan_inbox as service


@pytest.mark.parametrize(
    'viewer, state, current, expected_pending, expected_state',
    [
        (22, 'review_required', True, 1, 'Pending review'),
        (17, 'review_required', True, 0, None),
        (17, 'acknowledgement_recorded', True, 0, 'Acknowledged'),
        (17, 'revoked', True, 0, 'Withdrawn'),
        (22, 'review_required', False, 0, None),
    ],
)
def test_pending_checker_and_requester_outcome_use_same_plan(
    monkeypatch, viewer, state, current, expected_pending, expected_state
):
    app = Flask(__name__)
    app.add_url_rule(
        '/plans',
        'platform_operations.infrastructure_automation.index',
        lambda: '',
    )
    connection = Obj(id=2, name='Lab X300')
    job = Obj(public_id='canonical-job', requested_by_user_id=17)
    fingerprint = 'a' * 64
    monkeypatch.setattr(service, '_eligible_viewer', lambda _: True)
    monkeypatch.setattr(service, '_candidate_plans', lambda: [(connection, job)])
    monkeypatch.setattr(service, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(
        service,
        'committed_kubespray_plan_currentness',
        lambda _: Obj(
            state='current_for_review' if current else 'expired',
            job_public_id=job.public_id,
            plan_fingerprint=fingerprint,
            presentation=lambda: {},
        ),
    )
    monkeypatch.setattr(
        service,
        'plan_acknowledgement_posture',
        lambda **_: {
            'state': state,
            'can_acknowledge': viewer != 17,
        },
    )
    with app.test_request_context():
        result = service.get_kubespray_plan_work_inbox(user_id=viewer)
    assert result['pending_count'] == expected_pending
    if expected_state is None:
        assert result['items'] == []
    else:
        (item,) = result['items']
        assert item['state'] == expected_state
        assert parse_qs(urlsplit(item['action_url']).query)['review_plan'] == [fingerprint]


def test_inbox_denies_before_loading_plan_data(monkeypatch):
    monkeypatch.setattr(service, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(service, '_eligible_viewer', lambda _: False)
    monkeypatch.setattr(service, '_candidate_plans', lambda: pytest.fail('Unauthorized viewer reached Plan data'))
    assert service.get_kubespray_plan_work_inbox(user_id=22)['items'] == []


@pytest.fixture
def sqlite_app():
    from app.extensions.db import db

    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    db.init_app(app)
    with app.app_context():
        yield app
        db.session.remove()


def test_activity_audit_uses_canonical_plan_events_without_other_targets(sqlite_app):
    from app.access.activity_audit.administrative_sources import build_administrative_evidence_context
    from app.extensions.db import db
    from app.models.audit import AuditEvent

    AuditEvent.__table__.create(db.engine, checkfirst=True)
    db.session.add_all(
        [
            AuditEvent(
                action='automation.kubespray.plan_acknowledged',
                target_type='automation_kubespray_plan_approval',
                target_id='2',
                summary='Plan acknowledged; execution remains blocked.',
            ),
            AuditEvent(
                action='automation.kubespray.plan_acknowledgement_revoked',
                target_type='automation_kubespray_plan_approval',
                target_id='2',
                summary='Plan acknowledgement withdrawn.',
            ),
            AuditEvent(
                action='automation.kubespray.plan_acknowledged',
                target_type='not_a_plan_approval',
                target_id='2',
                summary='Unrelated target.',
            ),
        ]
    )
    db.session.commit()
    context = build_administrative_evidence_context(
        scope='kubespray-plan',
        page=1,
        outcome='acknowledged',
        can_view_jobs=False,
        can_manage_tenants=False,
        can_review_kubespray=True,
    )
    assert [row['status_label'] for row in context['rows']] == ['Acknowledged']
    assert context['rows'][0]['summary'] == 'Plan acknowledged; execution remains blocked.'
    assert (
        build_administrative_evidence_context(
            scope='kubespray-plan',
            page=1,
            can_view_jobs=False,
            can_manage_tenants=False,
        )
        is None
    )
