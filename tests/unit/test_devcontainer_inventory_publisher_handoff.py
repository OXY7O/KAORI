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
