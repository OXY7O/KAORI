"""Non-destructive paired Local reconciliation and atomic selection contracts."""

import hashlib
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import local_reconciliation as reconciliation
from app.artifact_storage import local_profile, transition_coordinator


@pytest.fixture
def roots(tmp_path):
    source = tmp_path / 'legacy'
    destination = tmp_path / 'artifact-storage' / 'report'
    source.mkdir()
    destination.mkdir(parents=True)
    return local_profile.CommittedLocalStorage(source), local_profile.CommittedLocalStorage(destination)


def test_copy_is_idempotent_and_preserves_original(roots):
    source, target = roots
    path = source.root_dir / 'report.pdf'
    path.write_bytes(b'report')
    digest = hashlib.sha256(b'report').hexdigest()
    for _ in range(2):
        assert reconciliation._copy_verified_object(source, target, 'report.pdf', 6, digest) == digest
    copied = target.root_dir / 'report.pdf'
    assert copied.read_bytes() == path.read_bytes()
    assert not copied.samefile(path)


def test_conflicting_destination_is_not_overwritten(roots):
    source, target = roots
    (source.root_dir / 'report.pdf').write_bytes(b'report')
    (target.root_dir / 'report.pdf').write_bytes(b'other!')
    with pytest.raises(ValueError, match='differs'):
        reconciliation._copy_verified_object(source, target, 'report.pdf', 6, None)
    assert (source.root_dir / 'report.pdf').read_bytes() == b'report'
    assert (target.root_dir / 'report.pdf').read_bytes() == b'other!'


def test_wrong_archive_checksum_does_not_publish(roots):
    source, target = roots
    (source.root_dir / 'archive.gz').write_bytes(b'archive')
    with pytest.raises(ValueError, match='checksum differs'):
        reconciliation._copy_verified_object(source, target, 'archive.gz', 7, '0' * 64)
    assert not (target.root_dir / 'archive.gz').exists()


def test_hardlink_alias_is_denied(roots):
    source, target = roots
    original = source.root_dir / 'report.pdf'
    original.write_bytes(b'report')
    (target.root_dir / 'report.pdf').hardlink_to(original)
    with pytest.raises(ValueError, match='aliases'):
        reconciliation._copy_verified_object(source, target, 'report.pdf', 6, None)
    assert original.read_bytes() == b'report'


def test_pair_intent_commits_before_copy_and_failure_keeps_drain(monkeypatch):
    session = Mock(new=[], dirty=[], deleted=[])
    monkeypatch.setattr(reconciliation, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(reconciliation, 'storage_runtime_pair_lock', nullcontext)
    monkeypatch.setattr(reconciliation, 'require_transition_quiescence', Mock())
    monkeypatch.setattr(reconciliation, 'stage_transition_intent', Mock(side_effect=[('a', {}), ('r', {})]))

    def interrupted(*args, **kwargs):
        session.commit.assert_called_once()
        raise OSError('copy interrupted')

    monkeypatch.setattr(reconciliation, '_stage_pair', interrupted)
    with pytest.raises(OSError, match='interrupted'):
        reconciliation.prepare_reconciled_local_pair(
            expected_epochs={'archive': 0, 'report': 0},
            retained_revisions={'archive': None, 'report': None}, actor_id=1,
        )
    session.commit.assert_called_once()
    session.rollback.assert_called_once()


def test_pair_selection_rolls_back_both_on_second_failure(monkeypatch, tmp_path):
    session = Mock(new=[], dirty=[], deleted=[])
    monkeypatch.setattr(reconciliation, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(reconciliation, 'storage_runtime_pair_lock', nullcontext)
    monkeypatch.setattr(reconciliation, 'require_transition_quiescence', Mock())
    monkeypatch.setattr(reconciliation, '_locked_authority', Mock(
        return_value=SimpleNamespace(active_source='legacy', requested_backend='local'),
    ))
    monkeypatch.setattr(local_profile, 'require_local_profile', lambda domain: SimpleNamespace(
        root_dir=str(tmp_path / domain),
    ))
    staged = Mock(side_effect=[{'domain': 'archive'}, ValueError('second target changed')])
    monkeypatch.setattr(transition_coordinator, '_stage_prepared_selection', staged)
    with pytest.raises(ValueError, match='second target changed'):
        reconciliation.commit_reconciled_local_pair(
            tokens={'archive': 'a', 'report': 'r'}, epochs={'archive': 1, 'report': 1}, actor_id=1,
        )
    assert staged.call_count == 2
    session.commit.assert_not_called()
    session.rollback.assert_called_once()
