from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

NOW = datetime(2026, 12, 20, tzinfo=UTC)


@pytest.mark.parametrize('state', ['current', 'expired', 'unapproved'])
def test_current_review_is_derived_from_database_not_operator_input(monkeypatch, state):
    from scripts.devcontainer import inventory_publisher_handoff as handoff

    expires = NOW + timedelta(minutes=-1 if state == 'expired' else 5)
    found = SimpleNamespace(
        id=9,
        metadata_json={
            'requester_id': 6,
            'state': 'pending' if state == 'unapproved' else 'reviewed',
            'expires_at': expires.isoformat(),
        },
    )
    monkeypatch.setattr(handoff, 'load_latest_review', lambda connection: found)
    prepared = []
    monkeypatch.setattr(handoff, 'prepare_live_candidate', lambda **kwargs: prepared.append(kwargs) or {'public': True})
    args = dict(
        connection=2,
        provider=1,
        target='kaori-dev-fresh-vscode-' + 'a' * 16,
        source='a' * 40,
        image='sha256:' + 'b' * 64,
        cluster='cluster',
        public_pem='test',
        now=NOW,
    )
    if state != 'current':
        with pytest.raises(ValueError):
            handoff.current_candidate(**args)
        assert not prepared
        return
    assert handoff.current_candidate(**args) == {'requester': 6, 'candidate': {'public': True}}
    assert prepared == [{**args, 'requester': 6, 'review_event': 9}]


def test_dirty_worktree_is_rejected_before_any_publisher_preparation(tmp_path, monkeypatch):
    import subprocess

    from scripts.devcontainer import inventory_publisher_handoff as handoff

    def git(*args: str):
        subprocess.run(['git', *args], cwd=tmp_path, check=True, capture_output=True)

    git('init', '-q')
    source = tmp_path / 'editor.py'
    source.write_text('original\n')
    git('add', 'editor.py')
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'fixture')
    source.write_text('uncommitted\n')
    monkeypatch.setattr(handoff, 'ROOT', tmp_path)
    monkeypatch.setattr(handoff.runpy, 'run_path', lambda *_: pytest.fail('publisher preparation started'))
    assert handoff.local_handoff(2, review=False) == 43


@pytest.mark.parametrize('review', [False, True])
def test_unstageable_source_is_reported_before_asking_for_inventory_review(monkeypatch, capsys, review):
    import json

    from scripts.devcontainer import inventory_publisher_handoff as handoff

    installed, current = 'a' * 40, 'b' * 40
    cluster = 'c4aaae88-0a9c-49d8-95a3-a38b48f46763'
    monkeypatch.setattr(handoff, '_stage_source_clean', lambda: True)
    for stream in (handoff.sys.stdin, handoff.sys.stdout, handoff.sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    monkeypatch.setattr(handoff.runpy, 'run_path', lambda *_: {
        'preflight': lambda: ('local', '', 'c' * 32, current),
        'STATE_VOLUME': 'fixture-state',
        'prepare_operator': lambda *_: 'fixture-helper',
    })

    def output(command, **kwargs):
        if 'volume' in command:
            return 'portable-operator-state-v1'
        if 'run' in command:
            return json.dumps([installed, cluster])
        pytest.fail('live review or workspace inspection started before source compatibility')

    calls = []

    def run(command, **kwargs):
        if command[:2] == ['bash', '-c'] and command[-2:] == [installed, current]:
            calls.append(command)
            return SimpleNamespace(returncode=1)
        pytest.fail('unexpected command before source qualification')

    monkeypatch.setattr(handoff.subprocess, 'check_output', output)
    monkeypatch.setattr(handoff.subprocess, 'run', run)
    assert handoff.local_handoff(2, review=review) == 44
    assert len(calls) == 1
    assert 'PUBLISHER_HANDOFF=BLOCKED_PUBLISHER_STAGE_SOURCE' in capsys.readouterr().err
