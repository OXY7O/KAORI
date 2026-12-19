"""The browser may send only the exact approved review to a separate writer."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation.kubernetes import inventory_publication_handoff as handoff


def payload():
    return {
        'operation': 'c4aaae88-0a9c-49d8-95a3-a38b48f46763',
        'cluster': 'c4aaae88-0a9c-49d8-95a3-a38b48f46762',
        'actor': 3,
        'connection': 4,
        'review_event': 5,
        'web_uid': 1001,
        'writer_uid': 1002,
        'fingerprint': 'a' * 64,
        'expires': (datetime.now(UTC) + timedelta(minutes=2)).isoformat(),
    }


@pytest.fixture
def admission(monkeypatch):
    import json

    data = payload()
    monkeypatch.setattr(handoff, 'read_authority_file', lambda *_, **kwargs: json.dumps(data).encode())
    assert handoff.intent() is not None
    return data


def test_rejects_untrusted_intents(monkeypatch, admission):
    import json

    for invalid in (
        admission | {'token': 'never-accepted'},
        admission | {'writer_uid': admission['web_uid']},
        admission | {'expires': '2020-12-01T00:00:00+00:00'},
        admission | {'review_event': True},
        admission | {'fingerprint': 'wrong'},
    ):
        monkeypatch.setattr(handoff, 'read_authority_file', lambda *args, d=invalid, **kwargs: json.dumps(d).encode())
        assert handoff.intent() is None


def test_ui_matches_exact_actor_connection_review_and_socket(monkeypatch, admission):
    monkeypatch.setattr(handoff, 'socket_ready', lambda *_: True)
    assert handoff.for_review(actor=3, connection=4, review_event=5) == handoff.intent()
    assert handoff.for_review(actor=1, connection=4, review_event=5) is None
    assert handoff.for_review(actor=3, connection=4, review_event=6) is None
    monkeypatch.setattr(handoff, 'socket_ready', lambda *_: False)
    assert handoff.for_review(actor=3, connection=4, review_event=5) is None


def test_writer_accepts_only_exact_frame_and_returns_exact_committed_receipt(monkeypatch, admission):
    selected = handoff.intent()
    conn = object()
    seen = []
    request = selected.request()
    monkeypatch.setattr(handoff.os, 'geteuid', lambda: selected.writer_uid)
    monkeypatch.setattr(handoff, 'peer_uid', lambda *_: selected.web_uid)
    monkeypatch.setattr(handoff, 'read_frame', lambda *_: request | {'unknown': 'forbidden'})
    monkeypatch.setattr(handoff, 'send_frame', lambda _, data: seen.append(data))
    committed = SimpleNamespace(fingerprint=selected.fingerprint, version=1, execution_authorized=False)
    with pytest.raises(ValueError):
        handoff.serve_one(conn, selected, publish=lambda _: committed)
    assert seen == []
    monkeypatch.setattr(handoff, 'read_frame', lambda *_: request)
    handoff.serve_one(conn, selected, publish=lambda _: committed)
    assert seen == [selected.receipt()]


def test_publish_route_accepts_only_event_id_then_rechecks_committed_receipt(monkeypatch):
    from inspect import unwrap

    from werkzeug.exceptions import BadRequest, ServiceUnavailable

    from app import create_app
    from app.infrastructure_automation import plan_routes

    app = create_app('testing')
    approved = SimpleNamespace(fingerprint='a' * 64)
    connection = SimpleNamespace(id=4)
    seen = []
    monkeypatch.setattr(plan_routes, 'current_user', SimpleNamespace(id=3))
    monkeypatch.setattr(plan_routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(plan_routes, 'has_recent_kaori_admission', lambda *args, **kwargs: True)
    monkeypatch.setattr(plan_routes, 'get_enrollment_connection', lambda *_: connection)
    monkeypatch.setattr(plan_routes, 'is_source_only_inventory_preparation', lambda *_: True)
    monkeypatch.setattr(plan_routes, 'validate_csrf', lambda *_: None)
    monkeypatch.setattr(handoff, 'for_review', lambda **kwargs: approved if kwargs['review_event'] == 5 else None)
    monkeypatch.setattr(handoff, 'submit', lambda selected: seen.append(selected) is None)
    monkeypatch.setattr(plan_routes, 'inventory_review_status_inputs', lambda *args, **kwargs: (5, 'p', 's'))
    monkeypatch.setattr(plan_routes, 'queue_transient_feedback', lambda **kwargs: seen.append(kwargs['status']))
    monkeypatch.setattr(
        plan_routes,
        'committed_inventory_receipt_review',
        lambda *_: SimpleNamespace(state='not_recorded', fingerprint=None),
    )

    handler = unwrap(plan_routes.publish_inventory_configuration)
    with app.test_request_context(method='POST', data={'csrf_token': 'test', 'review_event': '5', 'token': 'no'}):
        with pytest.raises(BadRequest):
            handler(4)
    with app.test_request_context(method='POST', data={'csrf_token': 'test', 'review_event': '6'}):
        with pytest.raises(ServiceUnavailable):
            handler(4)
    assert seen == []
    with app.test_request_context(method='POST', data={'csrf_token': 'test', 'review_event': '5'}):
        assert handler(4).status_code == 303
    assert seen == [approved, 'warning']

    monkeypatch.setattr(
        plan_routes,
        'committed_inventory_receipt_review',
        lambda *_: SimpleNamespace(state='historical_aligned', fingerprint=approved.fingerprint),
    )
    with app.test_request_context(method='POST', data={'csrf_token': 'test', 'review_event': '5'}):
        assert handler(4).status_code == 303
    assert seen == [approved, 'warning', approved, 'success']


@pytest.mark.parametrize('result', ['committed', 'stale', 'commit_failed'])
def test_native_writer_only_returns_after_durable_readback(monkeypatch, admission, result):
    from app.bootstrap import inventory_publisher_operator as operator
    from app.common.secret_provider_contracts import SecretProviderError
    from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublisherEnrollment
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent

    selected = handoff.intent()
    kwargs = {
        'intent': LocalInventoryStoreIntent(4, 12, selected.cluster, 'kaori-automation', 'pod', 'service'),
        'enrollment': object(),
        'token': 'test-synthetic-publisher-token',
        'transport': SimpleNamespace(endpoint=operator.native.ENDPOINT, namespace=''),
    }
    ref = SimpleNamespace(fingerprint=selected.fingerprint if result != 'stale' else 'b' * 64)
    kwargs['enrollment'] = InventoryPublisherEnrollment(ref, 'test-policy', selected.expires)
    connection = SimpleNamespace(id=4)
    readback = operator.InventoryPublisherReadback(selected.fingerprint, 1)
    calls = []

    def record(*args, **kwargs):
        calls.append('commit')
        if result == 'commit_failed':
            raise RuntimeError('synthetic failed commit')

    monkeypatch.setattr(operator, '_require_native_publish_transaction', lambda: None, raising=False)
    monkeypatch.setattr(operator, '_require_native_publisher_registration', lambda *_: None, raising=False)
    monkeypatch.setattr(operator, '_source', lambda intent, *, lock: (connection, {'inventory': 'data'}), raising=False)
    monkeypatch.setattr(operator, 'is_source_only_inventory_preparation', lambda *_: True, raising=False)
    monkeypatch.setattr(operator, '_reference', lambda *args: ref, raising=False)
    monkeypatch.setattr(operator, 'publish_recorded_inventory', lambda **kw: (calls.append('provider'), readback)[1])
    monkeypatch.setattr(operator, '_persist_locked_receipt', record, raising=False)
    monkeypatch.setattr(
        operator,
        'db',
        SimpleNamespace(session=SimpleNamespace(rollback=lambda: calls.append('rollback'))),
        raising=False,
    )
    monkeypatch.setattr(handoff.os, 'geteuid', lambda: selected.writer_uid)

    def run():
        return operator.publish_inventory_for_admitted_peer(selected, **kwargs)

    if result == 'committed':
        assert run() == readback
        assert calls == ['provider', 'commit']
    elif result == 'stale':
        with pytest.raises(SecretProviderError):
            run()
        assert calls == ['rollback']
    else:
        with pytest.raises(RuntimeError):
            run()
        assert calls == ['provider', 'commit', 'rollback']


def test_publication_modal_only_renders_form_for_admitted_review():
    from flask import render_template

    from app import create_app

    app = create_app('testing')
    with app.test_request_context():
        fields = {
            'connection_id': 4,
            'review_status': 'reviewed',
            'receipt_state': 'not_recorded',
            'parser_verified': False,
        }
        blocked = render_template('infrastructure_automation/_inventory_publication_status.html', **fields)
        admitted = render_template(
            'infrastructure_automation/_inventory_publication_status.html', **fields, publish_review_id=5
        )
    assert '<form' not in blocked
    assert 'Separate publication authority required' in blocked
    assert 'name="review_event" value="5"' in admitted
    assert 'name="csrf_token"' in admitted and 'Publish Inventory' in admitted
    assert 'name="token"' not in admitted and 'name="provider_id"' not in admitted
