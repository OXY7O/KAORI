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

    def resolve(dispatch):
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

    monkeypatch.setattr(runtime, 'load_current_editor_review', resolve)
    monkeypatch.setattr(runtime, 'installer_listener', listener)
    monkeypatch.setattr(runtime, 'serve_grants', serve)
    args = dict(database_app=db, dispatch=INTENT.dispatch, reviewer_id=11, reviewer_uid=1202, reviewer_gid=1202,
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
