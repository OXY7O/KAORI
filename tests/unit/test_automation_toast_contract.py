"""The Automation modal and redirect use the existing operational toast."""

from pathlib import Path

import pytest
from flask import Flask, render_template

from app.platform_operations.notifications.feedback import pop_operational_feedback
from app.platform_operations.notifications.service import queue_transient_feedback


@pytest.fixture
def feedback_app():
    app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[2] / 'app/templates'))
    app.secret_key = 'fixture-only'
    app.jinja_env.globals.update(load_operational_feedback=pop_operational_feedback, csrf_token=lambda: 'fixture')
    return app


@pytest.mark.parametrize('status', ['success', 'warning', 'error', 'info'])
def test_picker_fragment_delivers_shared_toast_once(feedback_app, status):
    with feedback_app.test_request_context('/'):
        queue_transient_feedback(
            status=status,
            title='SSH Metadata Review',
            message='Review result.',
            detail='Credential use remains unchanged.',
            action_url='/plans',
            action_label='Open Plans',
        )
        html = render_template(
            'infrastructure_automation/_access_reference_content.html',
            ssh_reference_modal=True,
            reauth_required=True,
            choices=[],
        )
        assert 'hx-swap-oob="beforeend:#operational-toast-stack"' in html
        assert 'SSH Metadata Review' in html
        assert 'Open Plans' in html
        assert 'Credential use remains unchanged.' in html
        assert pop_operational_feedback() is None
        assert 'data-operational-toast' not in render_template(
            'infrastructure_automation/_access_reference_content.html',
            ssh_reference_modal=True,
            reauth_required=True,
            choices=[],
        )


def test_committed_audit_badge_does_not_create_second_event(feedback_app):
    with feedback_app.test_request_context('/'):
        feedback = queue_transient_feedback(
            status='success',
            title='SSH Access Reviewed',
            message='Record committed.',
            committed_audit=True,
        )
        html = render_template('components/operational_toast.html', **feedback)
        assert 'Activity Audit' in html
        assert feedback['activity_audit_saved']
        assert not feedback['notification_deck_visible']
        assert not queue_transient_feedback(status='warning', title='Rejected', message='No record.')[
            'activity_audit_saved'
        ]


@pytest.mark.parametrize(
    ('template', 'context'),
    [
        ('_ssh_import_review.html', {'approved': True, 'toast_fragment': True, 'review_id': 1}),
        (
            '_inventory_request_feedback.html',
            {'recorded': True, 'title': 'Inventory Review Requested', 'message': 'Recorded.'},
        ),
    ],
)
def test_other_automation_fragments_deliver_same_toast(feedback_app, template, context, monkeypatch):
    monkeypatch.setitem(feedback_app.jinja_env.globals, 'url_for', lambda *_args, **_kwargs: '/fixture')
    with feedback_app.test_request_context('/'):
        queue_transient_feedback(status='success', title='Review Submitted', message='Review result.')
        html = render_template('infrastructure_automation/' + template, connection_id=2, **context)
        assert 'hx-swap-oob="beforeend:#operational-toast-stack"' in html
        assert 'Review Submitted' in html
        assert pop_operational_feedback() is None
