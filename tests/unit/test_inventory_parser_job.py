"""Parser jobs may only process their exact canonical inventory request."""

from types import SimpleNamespace

import pytest

from app.platform_operations.jobs.fingerprint import payload_fingerprint

FP = 'a' * 64


@pytest.mark.parametrize(
    'change',
    [
        {},
        {'scope_key': '8'},
        {'operation': 'apply'},
        {'celery_task_id': 'other'},
        {'parameter_fingerprint': 'b' * 64},
        {'requested_by_user_id': None},
    ],
)
def test_parser_worker_accepts_only_the_canonical_job(change):
    from app.infrastructure_automation.kubernetes.inventory_parser_job import (
        PARSER_OPERATION,
        parser_parameters,
        qualifies_parser_job,
    )

    row = dict(
        celery_task_id='task-parser',
        requested_by_user_id=7,
        integration_instance_id=2,
        integration_type='configuration_automation',
        job_type='infrastructure_automation',
        operation=PARSER_OPERATION,
        queue_name='automation',
        scope_type='ansible_source_connection',
        scope_key='2',
        parameter_fingerprint=payload_fingerprint(parser_parameters(FP)),
    )
    assert qualifies_parser_job(SimpleNamespace(**(row | change)), 2, FP, 'task-parser') is (not change)


def test_parser_dispatch_parameters_never_include_inventory_or_execution_fields():
    from app.infrastructure_automation.kubernetes.inventory_parser_job import parser_parameters

    assert parser_parameters(FP) == {'fingerprint': FP, 'execution_authorized': False}
    for bad in ('../../host', 'A' * 64, True, None):
        with pytest.raises(ValueError):
            parser_parameters(bad)


@pytest.mark.parametrize('mode', ['disabled', 'bad_scope', 'queued'])
def test_parser_post_dispatches_only_the_exact_form(monkeypatch, mode):
    from inspect import unwrap

    from werkzeug.exceptions import HTTPException

    from app import create_app
    from app.infrastructure_automation import plan_routes

    app = create_app('testing')
    connection = object()
    dispatched = []
    monkeypatch.setattr(plan_routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(plan_routes, 'parser_review_enabled', lambda: mode != 'disabled')
    monkeypatch.setattr(plan_routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(plan_routes, 'has_recent_kaori_admission', lambda *_a, **_kw: True)
    monkeypatch.setattr(plan_routes, 'validate_csrf', lambda *_: None)
    monkeypatch.setattr(plan_routes, 'current_user', SimpleNamespace(id=7))
    monkeypatch.setattr(plan_routes, 'get_enrollment_connection', lambda _: connection)
    monkeypatch.setattr(plan_routes, 'is_source_only_inventory_preparation', lambda _: True)
    monkeypatch.setattr(plan_routes, 'queue_transient_feedback', lambda **_: None)

    def dispatch(value, **kwargs):
        dispatched.append((value, kwargs))
        return object(), True

    monkeypatch.setattr(plan_routes, 'dispatch_inventory_parser_review', dispatch)
    data = {'csrf_token': 'synthetic', 'fingerprint': FP}
    if mode == 'bad_scope':
        data['playbook'] = 'not accepted'
    with app.test_request_context(method='POST', data=data):
        if mode != 'queued':
            with pytest.raises(HTTPException) as error:
                unwrap(plan_routes.inventory_parser_review)(2)
            assert error.value.code == (404 if mode == 'disabled' else 400)
            assert dispatched == []
        else:
            assert unwrap(plan_routes.inventory_parser_review)(2).status_code == 303
            assert dispatched == [(connection, {'fingerprint': FP, 'actor_id': 7})]
