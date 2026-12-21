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
