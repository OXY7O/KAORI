"""Source-only UI fragment route: scope, exact actions and conservative commit readback."""

from inspect import unwrap
from types import SimpleNamespace

import pytest
from flask import Flask
from werkzeug.exceptions import HTTPException
from wtforms.validators import ValidationError

from app.infrastructure_automation import host_routes as routes
from app.infrastructure_automation import remote_combined_technical_review_ui as ui


@pytest.mark.parametrize(
    'mode',
    [
        'get',
        'post',
        'bad-csrf',
        'extra-field',
        'stale-identity',
        'stale-wrong-guard',
        'stale-wrong-operation',
        'stale-direct',
        'disabled',
        'foreign-connection',
        'source-missing',
        'stage-denied',
        'readback-unknown',
        'commit-unknown',
    ],
)
def test_exact_review_fragment_guards_and_commit_readback(monkeypatch, mode):
    app = Flask(__name__)
    calls = []
    rendered = []
    source = SimpleNamespace(fingerprint='b' * 64, revision='c' * 40)
    guard = 'a' * 64
    posture = ui.CombinedReviewPosture('ready', 'Ready for Review', 'info', 'Review', guard=guard, may_request=True)

    class DB:
        def rollback(self):
            calls.append('rollback')

        def commit(self):
            calls.append('commit')
            if mode == 'commit-unknown':
                raise RuntimeError('synthetic unknown commit')

    monkeypatch.setattr(routes, 'db', SimpleNamespace(session=DB()))
    monkeypatch.setattr(routes, 'review_enabled', lambda: mode != 'disabled')
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(
        routes,
        'get_enrollment_connection',
        lambda cid: SimpleNamespace(id=cid, environment='development', lifecycle_status='active'),
    )
    monkeypatch.setattr(routes, 'is_source_only_inventory_preparation', lambda c: mode != 'foreign-connection')
    monkeypatch.setattr(routes, 'current_user', SimpleNamespace(id=12, auth_source='database', is_active=True))
    monkeypatch.setattr(routes, 'login_fresh', lambda: not mode.startswith('stale-'))
    monkeypatch.setattr(routes, 'has_recent_kaori_admission', lambda *a, **kw: True)
    monkeypatch.setattr(routes, 'begin_security_review_transaction', lambda: calls.append('begin'))

    def csrf(value):
        if mode == 'bad-csrf' or value != 'token':
            raise ValidationError()

    monkeypatch.setattr(routes, 'validate_csrf', csrf)
    monkeypatch.setattr(routes, 'url_for', lambda *a, **kw: '/plans')
    monkeypatch.setattr(routes, 'is_htmx_request', lambda: mode != 'stale-direct')
    monkeypatch.setattr(routes, 'htmx_target', lambda: 'automation-combined-review-slot')
    monkeypatch.setattr(ui, 'read_combined_review_source', lambda: None if mode == 'source-missing' else source)
    monkeypatch.setattr(ui, 'review_combined_request', lambda **kw: calls.append('posture') or posture)

    from app.infrastructure_automation import network_readiness_ui as readiness

    def network(**kw):
        assert kw['source'] is source and kw['connection_id'] == 2 and kw['read_source']() is source
        return {'state': 'policy_evidence_required', 'path_count': 10}

    monkeypatch.setattr(readiness, 'read_network_readiness', network)

    def stage(**kw):
        calls.append('stage')
        assert (
            kw['viewer_id'] == 12 and kw['connection_id'] == 2 and kw['guard'] == guard and kw['operation'] == 'request'
        )
        return None if mode == 'stage-denied' else object()

    monkeypatch.setattr(ui, 'stage_review_action', stage)
    monkeypatch.setattr(
        ui, 'verify_review_action', lambda *a, **kw: calls.append('readback') or mode != 'readback-unknown'
    )

    def render(name, **kwargs):
        rendered.append((name, kwargs))
        return 'fragment'

    monkeypatch.setattr(routes, 'render_template', render)
    monkeypatch.setattr(routes, 'queue_transient_feedback', lambda **kw: calls.append('feedback'))

    method = 'GET' if mode == 'get' else 'POST'
    data = {'csrf_token': 'token', 'operation': 'request', 'guard': guard}
    if mode == 'extra-field':
        data['actor_id'] = '13'
    if mode == 'stale-wrong-guard':
        data['guard'] = 'c' * 64
    if mode == 'stale-wrong-operation':
        data['operation'] = 'withdraw'
    with app.test_request_context('/technical-review', method=method, data=data if method == 'POST' else None):
        if mode in (
            'bad-csrf',
            'extra-field',
            'stale-wrong-guard',
            'stale-wrong-operation',
            'disabled',
            'foreign-connection',
        ):
            expected = {
                'bad-csrf': 400,
                'extra-field': 400,
                'stale-wrong-guard': 409,
                'stale-wrong-operation': 409,
                'disabled': 404,
                'foreign-connection': 404,
            }[mode]
            with pytest.raises(HTTPException) as exc:
                unwrap(routes.combined_technical_review)(2)
            assert exc.value.code == expected
        elif mode in ('stale-identity', 'stale-direct'):
            response = unwrap(routes.combined_technical_review)(2)
            if mode == 'stale-direct':
                assert response.status_code == 303 and response.location == '/plans'
                assert 'feedback' in calls
            else:
                assert response[1] == 403 and response[2]['X-Kaori-Combined-Review'] == 'recent-sign-in-required'
                assert 'HX-Redirect' not in response[2] and 'feedback' not in calls
            assert 'stage' not in calls and 'commit' not in calls
        else:
            response = unwrap(routes.combined_technical_review)(2)
            assert response[0] == 'fragment' and response[2]['Cache-Control'] == 'no-store'
            assert rendered
            assert rendered[-1][1]['network_readiness'] == (
                None if mode == 'source-missing' else {'state': 'policy_evidence_required', 'path_count': 10}
            )
            if mode == 'post':
                assert calls.count('stage') == calls.count('commit') == calls.count('readback') == 1
            elif mode == 'readback-unknown':
                assert calls.count('commit') == 1 and calls.count('stage') == 1
                assert rendered[-1][1]['feedback']['tone'] == 'warning'
            elif mode == 'commit-unknown':
                assert calls.count('commit') == 1 and calls.count('stage') == 1 and 'readback' not in calls
                assert rendered[-1][1]['feedback']['tone'] == 'warning'
            elif mode == 'source-missing':
                assert rendered[-1][1]['posture']['state'] == 'unavailable'
                assert 'stage' not in calls
            else:
                assert 'commit' not in calls
    assert calls.count('stage') <= 1 and calls.count('commit') <= 1


@pytest.mark.parametrize('operation', ['request', 'acknowledge', 'withdraw', None])
@pytest.mark.parametrize('fresh', [True, False])
@pytest.mark.parametrize('changed', [True, False])
def test_rendered_review_fragment_has_exact_current_action_only(operation, fresh, changed):
    from pathlib import Path
    from urllib.parse import urlencode

    from jinja2 import Environment, FileSystemLoader, select_autoescape

    env = Environment(
        loader=FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'), autoescape=select_autoescape()
    )
    env.globals['url_for'] = lambda view, **kw: '/' + view + '?' + urlencode(kw)
    env.globals['csrf_token'] = lambda: 'fixture-token'
    env.filters['user_datetime'] = lambda _: '29 Dec 2026 09:40 WIB'
    guard = 'a' * 64
    posture = ui.CombinedReviewPosture(
        'ready',
        'Ready for Review',
        'info',
        'Review <source>',
        guard=guard,
        expires_at='2026-12-29T02:40:00Z',
        may_request=operation == 'request',
        may_acknowledge=operation == 'acknowledge',
        may_withdraw=operation == 'withdraw',
    )
    fragment = env.get_template('infrastructure_automation/_combined_technical_review_content.html')
    html = fragment.render(
        connection_id=2,
        posture=posture.presentation(),
        fresh=fresh,
        feedback=None,
        review_changed=changed,
        confirm_ref='e' * 64 if operation else None,
    )
    assert html.count('data-kaori-combined-review-content') == 1
    assert 'Review &lt;source&gt;' in html and '29 Dec 2026 09:40 WIB' in html
    for op in ('request', 'acknowledge', 'withdraw'):
        assert (f'name="operation" value="{op}"' in html) is (fresh and operation == op and not changed)
    assert ('Confirm Identity Required' in html) is (not fresh and operation is not None and not changed)
    if not fresh and operation is not None and not changed:
        assert 'plan_ref=' + 'e' * 64 in html
        assert 'hx-boost="false"' in html
    assert ('Check Current Review' in html) is changed
    assert 'name="actor_id"' not in html and 'name="worker_identity"' not in html
    assert 'does not authorize host access or execution' in html
    warning = fragment.render(
        connection_id=2,
        posture=posture.presentation(),
        fresh=True,
        feedback={'tone': 'warning', 'title': 'Review Not Verified', 'message': 'Check evidence.'},
        review_changed=False,
    )
    assert 'Check Current Review' in warning and 'name="operation"' not in warning


@pytest.mark.parametrize('combined_available', [True, False])
@pytest.mark.parametrize('current_review_available', [True, False])
def test_remote_review_panel_prioritizes_current_action_and_has_one_evidence_status(
    combined_available,
    current_review_available,
):
    from pathlib import Path

    from jinja2 import Environment, FileSystemLoader, select_autoescape

    env = Environment(
        loader=FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'), autoescape=select_autoescape()
    )
    env.globals['url_for'] = lambda view, **kw: '/' + view
    combined = {
        'state': 'partial',
        'label': 'Partial Evidence Recorded',
        'tone': 'attention',
        'description': 'Historical observations only.',
        'next_action': 'Complete independent checks.',
        'host_count': 3,
        'os_supported_count': 3,
        'capacity_sufficient_count': 3,
        'remaining': ('DNS Resolution',),
    }
    rail = {
        'combined_review_ui': current_review_available,
        'connection': {'id': 2},
        'remote_review': {'tone': 'info', 'label': 'Legacy Review Recorded', 'description': 'Legacy evidence.'},
    }
    html = env.get_template('infrastructure_automation/_remote_preflight_review_panel.html').render(
        details=rail,
        show_combined_technical=combined_available,
        show_remote_facts=False,
        combined_technical=combined,
        technical_review_open=current_review_available,
        technical_review_ref='a' * 64,
    )
    assert ('Legacy Review Recorded' in html) is not combined_available
    assert ('Partial Evidence Recorded' in html) is combined_available
    assert ('id="automation-combined-review-slot"' in html) is current_review_available
    if current_review_available:
        assert 'hx-trigger="load once"' in html
        assert html.index('id="automation-combined-review-slot"') < html.index(
            'data-kaori-combined-technical-evidence' if combined_available else 'Worker Receipt'
        )
    assert html.count('data-kaori-evidence-detail-panel') == 1
    assert 'Access, SSH trust, worker admission and runtime attestation remain separate' in html


def test_confirmation_digest_binds_actor_source_operation_and_does_not_accept_ambiguous_posture():
    from dataclasses import replace

    source = SimpleNamespace(fingerprint='b' * 64, revision='c' * 40)
    posture = ui.CombinedReviewPosture('ready', 'Ready', 'info', 'Review', guard='a' * 64, may_request=True)
    digest = ui.combined_review_digest(2, 12, source, posture)
    assert digest and digest != posture.guard
    assert digest != ui.combined_review_digest(2, 13, source, posture)
    assert digest != ui.combined_review_digest(3, 12, source, posture)
    assert digest != ui.combined_review_digest(2, 12, SimpleNamespace(fingerprint='d' * 64, revision='c' * 40), posture)
    assert digest != ui.combined_review_digest(2, 12, source, replace(posture, guard='f' * 64))
    assert ui.combined_review_digest(2, 12, source, replace(posture, may_acknowledge=True)) is None
    assert ui.combined_review_digest(2, 12, source, replace(posture, state='recorded')) is None
    assert ui.combined_review_digest(2, 12, source, replace(posture, may_request=False)) is None


@pytest.mark.parametrize('include_setup', [False, True])
def test_setup_guidance_visible_before_expiring_access_without_changing_review_gate(monkeypatch, include_setup):
    from datetime import UTC, datetime

    source = SimpleNamespace(fingerprint='b' * 64, revision='c' * 40)
    monkeypatch.setattr(ui.ledger, '_transaction', lambda: True)
    monkeypatch.setattr(ui.ledger, '_actor', lambda value: type(value) is int and value > 0)
    monkeypatch.setattr(ui.ledger, '_utc', lambda value: True)
    monkeypatch.setattr(ui, '_discover', lambda cid: None)
    monkeypatch.setattr(ui.ledger, '_eligible_maker', lambda actor: actor == 12)
    monkeypatch.setattr(ui, '_target', lambda *args: None)

    def never(*args, **kwargs):
        pytest.fail('Pre-access guidance must not read installed packages or acquire request locks')

    monkeypatch.setattr(ui, 'read_native_setup_status', never)
    monkeypatch.setattr(ui, 'acquire_resource_admission_locks', never)
    result = ui.review_combined_request(
        source=source, connection_id=2, viewer_id=12, now=datetime.now(UTC), include_setup=include_setup
    )
    assert result.state == 'unavailable' and result.guard is None
    assert not any((result.may_request, result.may_acknowledge, result.may_withdraw, result.execution_authorized))
    if include_setup:
        assert result.source_setup.label == 'Verify Installer Setup'
        assert 'technical custody' in result.source_setup.message.lower()
        assert result.source_setup.registered_count is None
        assert result.source_setup.full_preflight_verified is False
    else:
        assert result.source_setup is None
