"""The browser may send only the exact approved review to a separate writer."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation.kubernetes import inventory_publication_handoff as handoff


@pytest.fixture
def admission(monkeypatch):
    scoped = handoff.PublisherScope('c4aaae88-0a9c-49d8-95a3-a38b48f46762', 4, 12, 1001, 1002)
    monkeypatch.setattr(handoff, 'publisher_scope', lambda: scoped)
    return scoped


def test_writer_accepts_only_exact_frame_and_returns_exact_committed_receipt(monkeypatch, admission):
    selected = handoff.PublicationDispatch(admission, 3, 5)
    conn = object()
    seen = []
    request = selected.request()
    monkeypatch.setattr(handoff.os, 'geteuid', lambda: admission.writer_uid)
    monkeypatch.setattr(handoff, 'peer_uid', lambda *_: admission.web_uid)
    monkeypatch.setattr(handoff, 'read_frame', lambda *_: request | {'unknown': 'forbidden'})
    monkeypatch.setattr(handoff, 'send_frame', lambda _, data: seen.append(data))
    committed = SimpleNamespace(fingerprint='a' * 64, version=1, execution_authorized=False)
    with pytest.raises(ValueError):
        handoff.serve_one(conn, admission, publish=lambda _: committed)
    assert seen == []
    for review_id in (5, 6):
        expected = handoff.PublicationDispatch(admission, 3, review_id)
        monkeypatch.setattr(handoff, 'read_frame', lambda *_: expected.request())
        handoff.serve_one(conn, admission, publish=lambda received: committed if received == expected else None)
        assert seen[-1] == expected.receipt(committed.fingerprint)


@pytest.mark.parametrize('case', ['ready', 'expired', 'wrong-peer', 'unknown-field'])
def test_status_frame_cannot_dispatch_publication(monkeypatch, admission, case):
    selected = handoff.PublicationDispatch(admission, 3, 5)
    conn = object()
    seen = []
    frame = selected.request() | {'action': 'status'}
    if case == 'unknown-field':
        frame['extra'] = True
    monkeypatch.setattr(handoff.os, 'geteuid', lambda: admission.writer_uid)
    monkeypatch.setattr(handoff, 'peer_uid', lambda *_: 999 if case == 'wrong-peer' else admission.web_uid)
    monkeypatch.setattr(handoff, 'read_frame', lambda *_: frame)
    monkeypatch.setattr(handoff, 'send_frame', lambda _, data: seen.append(data))

    def forbidden(_):
        pytest.fail('status must never dispatch publication')

    if case in ('wrong-peer', 'unknown-field'):
        with pytest.raises(ValueError):
            handoff.serve_one(conn, admission, publish=forbidden, status=lambda _: True)
        assert not seen
    else:
        handoff.serve_one(conn, admission, publish=forbidden, status=lambda dispatch: dispatch == selected and case == 'ready')
        assert seen == [{'action': 'status', 'review_event': 5, 'ready': case == 'ready'}]


@pytest.mark.parametrize('case', ['ready', 'expired', 'wrong-review', 'writer-stopped'])
def test_live_status_protocol_fails_closed_without_publish(monkeypatch, admission, tmp_path, case):
    import socket
    from concurrent.futures import ThreadPoolExecutor

    dispatch = handoff.PublicationDispatch(admission, 3, 5)
    path = tmp_path / 'publisher.sock'
    monkeypatch.setattr(handoff, 'SOCKET_PATH', path)
    monkeypatch.setattr(handoff, 'socket_ready', lambda scope: True)
    monkeypatch.setattr(handoff, 'peer_uid', lambda *_: admission.writer_uid)
    if case == 'writer-stopped':
        assert handoff.publication_ready(dispatch) is False
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        server.listen(1)
        server.settimeout(3)

        def observe():
            with server.accept()[0] as channel:
                assert handoff.read_frame(channel) == dispatch.request() | {'action': 'status'}
                handoff.send_frame(channel, {'action': 'status', 'review_event': 6 if case == 'wrong-review' else 5,
                                             'ready': case != 'expired'})

        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(observe)
            assert handoff.publication_ready(dispatch) is (case == 'ready')
            result.result(timeout=3)


def test_publish_route_accepts_only_event_id_then_rechecks_committed_receipt(monkeypatch):
    from inspect import unwrap

    from werkzeug.exceptions import BadRequest, Conflict, ServiceUnavailable

    from app import create_app
    from app.infrastructure_automation import plan_routes

    app = create_app('testing')
    approved = SimpleNamespace(fingerprint='a' * 64)
    connection = SimpleNamespace(id=4, metadata_json={})
    seen = []
    monkeypatch.setattr(plan_routes, 'current_user', SimpleNamespace(id=3))
    monkeypatch.setattr(plan_routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(plan_routes, 'has_recent_kaori_admission', lambda *args, **kwargs: True)
    monkeypatch.setattr(plan_routes, 'get_enrollment_connection', lambda *_: connection)
    monkeypatch.setattr(plan_routes, 'is_source_only_inventory_preparation', lambda *_: True)
    monkeypatch.setattr(plan_routes, 'validate_csrf', lambda *_: None)
    monkeypatch.setattr(handoff, 'for_review', lambda **kwargs: approved if kwargs['review_event'] == 5 else None)

    def publish(selected):
        seen.append(selected)
        return selected.fingerprint

    monkeypatch.setattr(handoff, 'submit', publish)
    monkeypatch.setattr(plan_routes, 'inventory_review_status_inputs', lambda *args, **kwargs: (5, 'p', 's'))
    monkeypatch.setattr(plan_routes, '_current_publish_fingerprint', lambda *args: None)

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
    with app.test_request_context(method='POST', data={'csrf_token': 'test', 'review_event': '5'}):
        with pytest.raises(Conflict):
            handler(4)
    assert seen == []
    monkeypatch.setattr(plan_routes, '_current_publish_fingerprint', lambda *args: approved.fingerprint)
    with app.test_request_context(method='POST', data={'csrf_token': 'test', 'review_event': '5'}):
        assert handler(4).status_code == 303
    assert seen == [approved, 'warning']

    def read_receipt(_):
        if seen.count(approved) == 2:
            return SimpleNamespace(state='parser_unchecked', fingerprint=approved.fingerprint)
        return SimpleNamespace(state='not_recorded', fingerprint=None)

    monkeypatch.setattr(plan_routes, 'committed_inventory_receipt_review', read_receipt)
    with app.test_request_context(method='POST', data={'csrf_token': 'test', 'review_event': '5'}):
        assert handler(4).status_code == 303
    assert seen == [approved, 'warning', approved, 'success']

    with app.test_request_context(method='POST', data={'csrf_token': 'test', 'review_event': '5'}):
        assert handler(4).status_code == 303
    assert seen == [approved, 'warning', approved, 'success', 'success']


@pytest.mark.parametrize('result', ['committed', 'stale', 'commit_failed', 'retire_failed', 'scope_lost'])
def test_native_writer_only_returns_after_durable_readback(monkeypatch, admission, result):
    from app.bootstrap import inventory_publisher_operator as operator
    from app.common.secret_provider_contracts import SecretProviderError
    from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublisherEnrollment
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent

    selected = handoff.PublicationIntent(
        'd2ac747a-8921-4fb3-8319-f6cb6b048c53',
        handoff.PublicationDispatch(admission, 3, 5),
        'a' * 64,
        datetime.now(UTC) + timedelta(minutes=2),
    )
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

    def retire():
        calls.append('retire')
        if result == 'retire_failed':
            raise ValueError('synthetic retirement failure')
        if result == 'scope_lost':
            monkeypatch.setattr(handoff, 'publisher_scope', lambda: None)

    kwargs['retire_credential'] = retire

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
        assert calls == ['provider', 'retire', 'commit']
    elif result == 'stale':
        with pytest.raises(SecretProviderError):
            run()
        assert calls == ['rollback']
    elif result == 'retire_failed':
        with pytest.raises(ValueError, match='retirement failure'):
            run()
        assert calls == ['provider', 'retire', 'rollback']
    elif result == 'scope_lost':
        with pytest.raises(SecretProviderError):
            run()
        assert calls == ['provider', 'retire', 'rollback']
    else:
        with pytest.raises(RuntimeError):
            run()
        assert calls == ['provider', 'retire', 'commit', 'rollback']


def test_publication_modal_only_renders_form_for_admitted_review():
    from flask import render_template

    from app import create_app

    app = create_app('testing')
    with app.test_request_context():
        fields = {
            'connection_id': 4,
            'review_status': 'reviewed',
            'receipt_state': 'not_recorded',
            'reviewed_snapshot_needs_publish': True,
            'parser_verified': False,
        }
        blocked = render_template('infrastructure_automation/_inventory_publication_status.html', **fields)
        admitted = render_template(
            'infrastructure_automation/_inventory_publication_status.html', **fields, publish_review_id=5
        )
    assert '<form' not in blocked
    assert 'Publisher setup required' in blocked
    assert 'Waiting for publication' in blocked
    assert 'name="review_event" value="5"' in admitted
    assert 'name="csrf_token"' in admitted and 'Publish Inventory' in admitted
    assert 'name="token"' not in admitted and 'name="provider_id"' not in admitted


def test_publication_status_distinguishes_stored_inventory_from_parser_verification():
    from flask import render_template

    from app import create_app

    app = create_app('testing')
    with app.test_request_context():
        pending = render_template(
            'infrastructure_automation/_inventory_publication_status.html',
            connection_id=4,
            review_status='reviewed',
            receipt_state='parser_unchecked',
            reviewed_snapshot_needs_publish=False,
            parser_verified=False,
            publish_review_id=None,
        )
    assert 'The inventory was stored and read back from OpenBao.' in pending
    assert 'Ansible has not yet verified the stored inventory.' in pending
    assert 'Publish Inventory' not in pending
    assert 'Publisher setup required' not in pending


@pytest.mark.parametrize('old,ready,fresh', [(True, True, True), (False, True, True), (True, False, True), (True, True, False)])
def test_publish_status_checks_exact_review_even_with_a_prior_receipt(monkeypatch, old, ready, fresh):
    from inspect import unwrap

    from app import create_app
    from app.infrastructure_automation import plan_routes

    app = create_app('testing')
    receipt = SimpleNamespace(state='parser_unchecked', fingerprint='a' * 64, parser_verified=False)
    review_fingerprint = 'b' * 64 if old else receipt.fingerprint
    monkeypatch.setattr(plan_routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(plan_routes, 'is_htmx_request', lambda: True)
    monkeypatch.setattr(plan_routes, 'htmx_target', lambda: 'automation-inventory-publication-status-content-4')
    monkeypatch.setattr(plan_routes, 'get_enrollment_connection', lambda *_: object())
    monkeypatch.setattr(plan_routes, 'is_source_only_inventory_preparation', lambda *_: True)
    monkeypatch.setattr(plan_routes, 'current_user', SimpleNamespace(id=3))
    monkeypatch.setattr(plan_routes, 'inventory_review_status_inputs', lambda *a, **kw: (5, 'pod', 'service'))
    monkeypatch.setattr(plan_routes, '_inventory_review_intent', lambda *a, **kw: object())
    monkeypatch.setattr(plan_routes, 'inventory_review_status', lambda *a, **kw: 'reviewed')
    monkeypatch.setattr(plan_routes, 'committed_inventory_receipt_review', lambda *_: receipt)
    monkeypatch.setattr(plan_routes, '_current_publish_fingerprint', lambda *_: review_fingerprint)
    monkeypatch.setattr(handoff, 'for_review', lambda **kw: object())
    monkeypatch.setattr(handoff, 'publication_ready', lambda _: ready, raising=False)
    monkeypatch.setattr(plan_routes, 'login_fresh', lambda: fresh)
    monkeypatch.setattr(plan_routes, 'has_recent_kaori_admission', lambda *a, **kw: fresh)
    with app.test_request_context():
        html = unwrap(plan_routes.inventory_publication_status)(4)
    assert ('>Publish Inventory<' in html) is (old and ready and fresh)
    assert ('Waiting for publication' in html) is old
    assert ('Ansible has not yet verified the stored inventory.' in html) is not old
