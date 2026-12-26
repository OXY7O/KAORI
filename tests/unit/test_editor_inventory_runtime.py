from contextlib import contextmanager
from dataclasses import replace

import pytest
from flask import Flask, current_app

from scripts.devcontainer import inventory_editor_runtime as runtime
from tests.unit.test_editor_inventory_publish_authority import INTENT, NOW


@pytest.mark.parametrize('case', ['ready', 'wrong_reviewer', 'expired', 'stopped', 'changed', 'deadline'])
def test_installer_receiver_checks_approval_once_before_binding_and_again_before_write(case, monkeypatch, tmp_path):
    db = Flask('protected-db')
    readings = []

    def resolve(dispatch, *, expected_request_event_id):
        assert expected_request_event_id == 1
        assert current_app._get_current_object() is db
        assert dispatch == INTENT.dispatch
        readings.append(dispatch)
        intent = INTENT
        if case == 'expired':
            intent = replace(intent, expires=NOW)
        elif case == 'changed' and len(readings) == 2:
            intent = replace(intent, fingerprint='b' * 64)
        return intent, 12 if case == 'wrong_reviewer' else 11

    opened = []

    @contextmanager
    def listener(path, *, reviewer_gid):
        assert path == tmp_path / 'private-socket' and reviewer_gid == 1202
        opened.append('open')
        try:
            yield 'qualified socket'
        finally:
            opened.append('closed')

    now_tick = [0]

    def serve(channel, **kwargs):
        assert channel == 'qualified socket'
        assert (kwargs['dispatch'], kwargs['reviewer_id'], kwargs['reviewer_uid']) == (INTENT.dispatch, 11, 1202)
        if case == 'deadline':
            now_tick[:] = [301]
            assert kwargs['stop_requested']()
        if case in ('deadline', 'changed'):
            with pytest.raises(ValueError, match='no longer current'):
                kwargs['resolve'](INTENT.dispatch)
            return False
        assert kwargs['resolve'](INTENT.dispatch) == (INTENT, 11)
        return True

    monkeypatch.setattr(runtime, 'observe_current_editor_review', resolve)
    monkeypatch.setattr(runtime, 'installer_listener', listener)
    monkeypatch.setattr(runtime, 'serve_grants', serve)
    args = dict(database_app=db, dispatch=INTENT.dispatch, reviewer_id=11, reviewer_uid=1202, reviewer_gid=1202,
                expected_request_event_id=1,
                socket_directory=tmp_path / 'private-socket', inbox=tmp_path / 'protected-inbox',
                stop_requested=lambda: case == 'stopped', clock=lambda: NOW, ticks=lambda: now_tick[0])
    if case in ('wrong_reviewer', 'expired'):
        with pytest.raises(ValueError, match='No current'):
            runtime.receiver_for_review(**args)
    else:
        assert runtime.receiver_for_review(**args) is (case == 'ready')
    assert opened == (['open', 'closed'] if case in ('changed', 'deadline', 'ready') else [])


def test_reviewer_uses_the_independent_database_app_per_request(monkeypatch, tmp_path):
    from scripts.devcontainer.inventory_editor_reviewer_identity import ReviewerBinding

    db = Flask('protected-db')
    web = Flask('isolated-reviewer')
    binding = ReviewerBinding('isolated', INTENT.cluster, INTENT.connection, 11)

    def resolve(_):
        assert current_app._get_current_object() is db
        return INTENT, 11

    monkeypatch.setattr(runtime, 'load_current_editor_review', resolve)
    def factory(*, dispatch, resolve_review, **_inspect):
        @web.get('/')
        def index():
            assert current_app._get_current_object() is web
            assert resolve_review(dispatch) == (INTENT, 11)
            assert current_app._get_current_object() is web
            return 'only reviewer'

        return web

    monkeypatch.setattr(runtime, 'create_bound_reviewer_confirmation_app', factory)
    app = runtime.reviewer_for_review(database_app=db, custody=tmp_path, binding=binding,
                                      dispatch=INTENT.dispatch, installer_socket=tmp_path / 'grant.sock')
    assert app.test_client().get('/').data == b'only reviewer'


@pytest.mark.parametrize('case', ['exact', 'wrong_request', 'changed_inventory', 'dirty_transaction'])
def test_receiver_observation_adapter_uses_one_readonly_snapshot(case, monkeypatch):
    from types import SimpleNamespace

    from app.infrastructure_automation.kubernetes import inventory_publication_audit, inventory_store
    from scripts import inventory_native_publish
    from scripts.devcontainer import inventory_editor_grant as grant

    calls = []
    clean = case != 'dirty_transaction'
    session = SimpleNamespace(
        in_transaction=lambda: not clean, new=[], dirty=[], deleted=[],
        execute=lambda statement: calls.append(str(statement)),
        rollback=lambda: calls.append('rollback'),
    )
    monkeypatch.setattr(grant, 'db', SimpleNamespace(session=lambda: session, engine=SimpleNamespace(
        dialect=SimpleNamespace(name='postgresql'),
    )), raising=False)

    def resolve(dispatch, *, now):
        assert dispatch == INTENT.dispatch and now.utcoffset().total_seconds() == 0
        calls.append('dispatch')
        return INTENT, 'snapshot inputs'

    def reference(inputs):
        assert inputs == 'snapshot inputs'
        calls.append('reference')
        return SimpleNamespace(fingerprint='b' * 64 if case == 'changed_inventory' else INTENT.fingerprint)

    def observe(ref, *, requester_id, expected_review_id, expected_request_event_id, now):
        assert requester_id == INTENT.actor and expected_review_id == INTENT.review_event
        assert ref.fingerprint == INTENT.fingerprint
        calls.append('exact observation')
        if expected_request_event_id != 1:
            raise ValueError('Wrong original request')
        return None, SimpleNamespace(reviewer_id=11)

    monkeypatch.setattr(inventory_native_publish, 'resolve_operation_snapshot', resolve, raising=False)
    monkeypatch.setattr(inventory_store, 'reference_for_inventory_observation', reference, raising=False)
    monkeypatch.setattr(inventory_publication_audit, 'observe_committed_inventory_approval', observe)

    args = dict(expected_request_event_id=2 if case == 'wrong_request' else 1)
    if case != 'exact':
        with pytest.raises(ValueError):
            grant.observe_current_editor_review(INTENT.dispatch, **args)
    else:
        assert grant.observe_current_editor_review(INTENT.dispatch, **args) == (INTENT, 11)
    prefix = ['SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY', 'dispatch', 'reference']
    assert calls == {
        'exact': prefix + ['exact observation', 'rollback'],
        'wrong_request': prefix + ['exact observation', 'rollback'],
        'changed_inventory': prefix + ['rollback'],
        'dirty_transaction': [],
    }[case]


@pytest.mark.parametrize('case', ['committed', 'wrong_peer', 'stale', 'drift', 'stopped'])
def test_pending_receiver_listens_before_review_and_rechecks_exact_decision(case, monkeypatch, tmp_path):
    from threading import Event
    from unittest.mock import Mock

    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    scope = INTENT.dispatch.scope
    pending = PendingReviewerRequest(
        LocalInventoryStoreIntent(scope.connection, scope.provider_id, scope.cluster, 'kaori-automation',
                                  '10.233.64.0/18', '10.233.0.0/18'),
        INTENT.actor, 11, 1, 'b' * 64,
    )
    state = Event()
    if case == 'stopped':
        state.set()
    events = []
    active_db = Flask('protected-receiver')
    channel = Mock()
    channel.__enter__ = Mock(return_value=channel)
    channel.__exit__ = Mock(return_value=False)
    listener = Mock()
    listener.accept.return_value = (channel, '')
    inbox = tmp_path / 'authority'

    @contextmanager
    def open_socket(path, *, reviewer_gid):
        assert (path, reviewer_gid) == (tmp_path / 'grant-channel', 1202)
        events.append('listening')
        yield listener

    def observe(request, **opts):
        assert events and events[0] == 'listening'
        assert request is pending and opts['scope'] == scope
        assert current_app._get_current_object() is active_db
        events.append('observed')
        if case == 'stale':
            raise ValueError('fixture stale decision')
        if case == 'drift' and events.count('observed') == 2:
            return replace(INTENT, fingerprint='d' * 64), 11
        return INTENT, 11

    def receive(connection, **kwargs):
        assert connection is channel
        assert (kwargs['dispatch'], kwargs['reviewer_id'], kwargs['directory']) == (INTENT.dispatch, 11, inbox)
        try:
            assert kwargs['resolve'](INTENT.dispatch) == (INTENT, 11)
        except ValueError:
            state.set()
            return False
        events.append('staged')
        return True

    def refused(_socket, reply):
        assert reply == {'status': 'refused'}
        state.set()

    monkeypatch.setattr(runtime, 'installer_listener', open_socket)
    monkeypatch.setattr(runtime, 'observe_pending_review_expiry', lambda *_a, **_kw: INTENT.expires)
    monkeypatch.setattr(runtime, 'observe_committed_pending_dispatch', observe, raising=False)
    monkeypatch.setattr(runtime, 'receive_grant', receive, raising=False)
    monkeypatch.setattr(runtime, 'peer_uid', lambda _: 1203 if case == 'wrong_peer' else 1202, raising=False)
    monkeypatch.setattr(runtime, 'send_frame', refused, raising=False)
    monkeypatch.setattr(runtime, 'os', Mock(**{'geteuid.return_value': 0}), raising=False)
    result = runtime.receiver_for_pending_review(database_app=active_db, pending=pending, scope=scope,
                                                 reviewer_uid=1202, reviewer_gid=1202,
                                                 socket_directory=tmp_path / 'grant-channel', inbox=inbox,
                                                 stop_requested=state.is_set, clock=lambda: NOW, ticks=lambda: 0)
    assert result is (case == 'committed')
    assert events == {
        'committed': ['listening', 'observed', 'observed', 'staged'],
        'wrong_peer': ['listening'], 'stale': ['listening', 'observed'],
        'drift': ['listening', 'observed', 'observed'], 'stopped': [],
    }[case]


def test_pending_receiver_delivers_signed_grant_over_real_distinct_uid_socket(monkeypatch):
    import os
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from time import monotonic, sleep

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.infrastructure_automation.kubernetes.editor_inventory_publish_authority import (
        editor_publication_grant_name,
    )
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_grant import issue_editor_grant
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    if os.geteuid() != 0 or not hasattr(os, 'fork'):
        pytest.skip('requires isolated root with Linux Unix peer credentials')
    scope = INTENT.dispatch.scope
    pending = PendingReviewerRequest(LocalInventoryStoreIntent(
        scope.connection, scope.provider_id, scope.cluster, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18',
    ), INTENT.actor, 11, 1, 'b' * 64)
    key = Ed25519PrivateKey.generate()
    grant = issue_editor_grant(current=lambda: (INTENT, 11), authenticated_reviewer=11, authenticated_at=NOW,
                               confirm=lambda _: True, sign=key.sign, clock=lambda: NOW)
    observed = []

    def find(request, *, scope):
        assert request is pending and scope == INTENT.dispatch.scope
        observed.append(True)
        return INTENT, 11

    monkeypatch.setattr(runtime, 'observe_pending_review_expiry', lambda *_a, **_kw: INTENT.expires)
    monkeypatch.setattr(runtime, 'observe_committed_pending_dispatch', find)
    with TemporaryDirectory(prefix='kaori-pending-peer-fixture-') as folder:
        root = Path(folder)
        root.chmod(0o711)
        channel, inbox = root / 'channel', root / 'authority'
        channel.mkdir()
        os.chown(channel, 0, 1202)
        channel.chmod(0o710)
        inbox.mkdir(mode=0o755)
        pin = inbox / 'editor-publish-reviewer.pub'
        pin.write_bytes(key.public_key().public_bytes_raw().hex().encode())
        pin.chmod(0o444)
        endpoint = channel / 'grant.sock'
        deadline = monotonic() + 6
        child = os.fork()
        if child == 0:
            try:
                os.setgroups([])
                os.setgid(1202)
                os.setuid(1202)
                while monotonic() < deadline and (not endpoint.exists() or endpoint.stat().st_mode & 0o777 != 0o660):
                    sleep(0.01)
                runtime.deliver_to_installer(endpoint, grant)
            except BaseException:
                os._exit(1)
            os._exit(0)
        try:
            assert runtime.receiver_for_pending_review(
                database_app=Flask('fixture-receiver'), pending=pending, scope=scope, reviewer_uid=1202,
                reviewer_gid=1202, socket_directory=channel, inbox=inbox,
                stop_requested=lambda: monotonic() >= deadline, clock=lambda: NOW,
            )
        finally:
            _, status = os.waitpid(child, 0)
        assert os.waitstatus_to_exitcode(status) == 0
        assert observed == [True, True]
        assert (inbox / editor_publication_grant_name(INTENT)).read_bytes() == grant
        assert not endpoint.exists()


@pytest.mark.parametrize('age,expected', [(301, False), (899, False), (900, True)])
def test_pending_review_cutoff_uses_original_request_expiry(age, expected):
    from datetime import timedelta

    from scripts.devcontainer.inventory_editor_reviewer_confirmation import pending_review_cutoff

    wall = [NOW]
    tick = [0.0]
    stop = pending_review_cutoff(NOW + timedelta(minutes=15), clock=lambda: wall[0], ticks=lambda: tick[0])
    wall[0] = NOW + timedelta(seconds=age)
    tick[0] = float(age)
    assert stop() is expected


def test_pending_review_cutoff_does_not_extend_on_clock_rollback():
    from datetime import timedelta

    from scripts.devcontainer.inventory_editor_reviewer_confirmation import pending_review_cutoff

    wall = [NOW + timedelta(minutes=10)]
    tick = [0.0]
    stop = pending_review_cutoff(NOW + timedelta(minutes=15), clock=lambda: wall[0], ticks=lambda: tick[0])
    wall[0] = NOW
    tick[0] = 300.0
    assert stop()


@pytest.mark.parametrize('offset', [-1, 0, 901])
def test_pending_review_cutoff_denies_expired_or_beyond_canonical_request(offset):
    from datetime import timedelta

    from scripts.devcontainer.inventory_editor_reviewer_confirmation import pending_review_cutoff

    with pytest.raises(ValueError):
        pending_review_cutoff(NOW + timedelta(seconds=offset), clock=lambda: NOW, ticks=lambda: 0.0)


@pytest.mark.parametrize('case', ['valid', 'wrong_event', 'wrong_maker', 'wrong_checker', 'wrong_fingerprint',
                                  'wrong_network', 'decision', 'expired', 'extended', 'future', 'authorized'])
def test_pending_window_is_bound_to_exact_committed_request(case):
    from datetime import timedelta
    from types import SimpleNamespace

    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import (
        PendingReviewerRequest,
        qualified_pending_review_expiry,
    )

    pending = PendingReviewerRequest(LocalInventoryStoreIntent(2, 1, 'fixture', 'kaori-automation',
                                     '10.233.64.0/18', '10.233.0.0/18'), 10, 11, 42, 'b'*64)
    start = NOW - timedelta(minutes=3)
    expires = start + timedelta(minutes=15)
    record = dict(state='pending', requester_id=10, assigned_reviewer_id=11, request_fingerprint='b'*64,
                  pod_cidr=pending.intent.pod_cidr, service_cidr=pending.intent.service_cidr,
                  requested_at=start.isoformat(), expires_at=expires.isoformat(),
                  publication_authorized=False, execution_authorized=False)
    event = SimpleNamespace(id=42, actor_user_id=10, action='automation.inventory.publication_requested',
                            target_type='automation_inventory_publication_review', target_id='2', metadata_json=record)
    if case == 'wrong_event':
        event.id = 43
    elif case == 'wrong_maker':
        event.actor_user_id = 12
    elif case == 'wrong_checker':
        record['assigned_reviewer_id'] = 12
    elif case == 'wrong_fingerprint':
        record['request_fingerprint'] = 'c'*64
    elif case == 'wrong_network':
        record['pod_cidr'] = '10.234.0.0/18'
    elif case == 'decision':
        record['state'] = 'reviewed'
    elif case == 'expired':
        record.update(requested_at=(NOW-timedelta(minutes=15)).isoformat(), expires_at=NOW.isoformat())
    elif case == 'extended':
        record['expires_at'] = (expires+timedelta(seconds=1)).isoformat()
    elif case == 'future':
        record.update(requested_at=(NOW+timedelta(seconds=1)).isoformat(),
                      expires_at=(NOW+timedelta(minutes=15,seconds=1)).isoformat())
    elif case == 'authorized':
        record['publication_authorized'] = True
    if case == 'valid':
        assert qualified_pending_review_expiry(event, pending=pending, now=NOW) == expires
    else:
        with pytest.raises(ValueError):
            qualified_pending_review_expiry(event, pending=pending, now=NOW)


@pytest.mark.parametrize('case', ['fresh', 'before-restore', 'stale', 'no-signal', 'stopped', 'expired'])
def test_deferred_readiness_requires_post_restore_fresh_maker_activity(case):
    from datetime import timedelta

    from scripts.devcontainer.inventory_editor_runtime import await_canonical_maker_readiness

    moment = NOW
    ready_at = NOW + timedelta(seconds=10)
    probes = []

    def pause(seconds):
        nonlocal moment
        moment += timedelta(seconds=seconds)

    def observe(restored, now):
        probes.append((restored, now))
        assert restored == ready_at and now >= restored
        return case == 'fresh' and now >= NOW + timedelta(seconds=30)

    result = await_canonical_maker_readiness(
        INTENT, NOW, restored=lambda: None if case == 'no-signal' else
        NOW - timedelta(seconds=1) if case == 'before-restore' else ready_at if moment >= ready_at else None,
        observe=observe, stopping=lambda: case == 'stopped', clock=lambda: moment, pause=pause,
    )
    assert result is (case == 'fresh')
    if case in ('before-restore', 'no-signal', 'stopped'):
        assert not probes
