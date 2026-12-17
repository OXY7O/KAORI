from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask, render_template

from app.integrations.secrets_management.secrets_pki.providers.openbao import routes
from app.integrations.validation import web
from app.platform_operations.notifications.feedback import pop_operational_feedback
from app.platform_operations.notifications.service import create_transient_feedback


@pytest.mark.parametrize(('operation', 'label'), [('validate', 'Full Validation'), ('refresh', 'Runtime Refresh')])
@pytest.mark.parametrize(
    ('outcome', 'status', 'timestamp_label'),
    [
        ('created', 'info', 'Queued just now'),
        ('active', 'info', 'No new job queued'),
        ('dispatch_error', 'error', 'Not queued'),
    ],
)
def test_openbao_request_feedback_matches_dispatch_outcome(
    monkeypatch, operation, label, outcome, status, timestamp_label
):
    templates = Path(__file__).resolve().parents[2] / 'app' / 'templates'
    app = Flask('openbao-feedback-fixture', template_folder=str(templates))
    app.secret_key = 'fixture-only'
    monkeypatch.setattr(routes, '_require_local', lambda: None)
    monkeypatch.setattr(routes, 'validate_csrf', lambda _token: None)
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id='12'))
    monkeypatch.setattr(
        routes,
        'get_connection',
        lambda _id: SimpleNamespace(
            enabled=True, integration_instance_id=31, integration_instance=SimpleNamespace(lifecycle_status='active')
        ),
    )
    monkeypatch.setattr(routes, 'url_for', lambda _endpoint, **_values: '/openbao/9')
    calls = []

    def enqueue(expected_operation):
        def stub(**kwargs):
            calls.append((expected_operation, kwargs))
            if outcome == 'dispatch_error':
                raise RuntimeError('fixture dispatch failed')
            return {}, outcome == 'created'

        return stub

    monkeypatch.setattr(routes, 'enqueue_instance_validation', enqueue('validate'))
    monkeypatch.setattr(routes, 'enqueue_runtime_health_refresh', enqueue('refresh'))
    with app.test_request_context('/', method='POST', data={'csrf_token': 'fixture-csrf'}):
        response = unwrap(routes.validate_connection)(9, operation)
        feedback = pop_operational_feedback()
        html = render_template('components/operational_toast.html', **feedback)

    assert response.status_code == 303
    assert response.location == '/openbao/9'
    assert calls == [
        (operation, {'integration_type': 'secrets_pki', 'integration_instance_id': 31, 'requested_by_user_id': 12})
    ]
    assert feedback['completed_label'] == timestamp_label
    assert timestamp_label in html
    assert 'Completed just now' not in html
    assert label in feedback['title']
    assert feedback['status'] == status
    assert not feedback['activity_audit_saved']
    assert not feedback['notification_deck_visible']


def test_transient_feedback_default_completion_label_stays_unchanged():
    feedback = create_transient_feedback(status='success', title='Done', message='Fixture action completed.')
    assert feedback['completed_label'] == 'Completed just now'


@pytest.mark.parametrize(
    ('operation', 'label', 'existing_operation'),
    [('validate', 'Full Validation', 'runtime_refresh'), ('refresh', 'Runtime Refresh', 'full_validation')],
)
def test_openbao_conflicting_observation_does_not_claim_requested_job_is_running(
    monkeypatch, operation, label, existing_operation
):
    app = Flask('openbao-conflict-fixture')
    app.secret_key = 'fixture-only'
    monkeypatch.setattr(routes, '_require_local', lambda: None)
    monkeypatch.setattr(routes, 'validate_csrf', lambda _token: None)
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id='12'))
    monkeypatch.setattr(
        routes,
        'get_connection',
        lambda _id: SimpleNamespace(
            enabled=True, integration_instance_id=31, integration_instance=SimpleNamespace(lifecycle_status='active')
        ),
    )
    monkeypatch.setattr(routes, 'url_for', lambda _endpoint, **_values: '/openbao/9')
    observed = []

    def find_existing(**kwargs):
        observed.append(kwargs)
        return SimpleNamespace(celery_task_id='fixture-conflict')

    def no_new_job(**_kwargs):
        pytest.fail('conflicting observations must not create or dispatch a duplicate job')

    monkeypatch.setattr(web, 'find_active_job', find_existing)
    monkeypatch.setattr(web, 'create_or_attach_job', no_new_job)
    monkeypatch.setattr(web, 'build_validation_snapshot', lambda _id: {'operation': existing_operation})
    with app.test_request_context('/', method='POST', data={'csrf_token': 'fixture-csrf'}):
        assert unwrap(routes.validate_connection)(9, operation).status_code == 303
        feedback = pop_operational_feedback()

    assert observed == [
        {'integration_type': 'secrets_pki', 'integration_instance_id': 31, 'operation': existing_operation}
    ]
    assert feedback['title'].casefold() == f'OpenBao {label} not queued'.casefold()
    assert feedback['completed_label'] == 'No new job queued'
