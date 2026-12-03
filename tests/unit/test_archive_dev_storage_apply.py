"""Explicit DEV Archive cutoff keeps original evidence and never deletes objects."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.platform_operations.data_lifecycle import storage_apply


def test_disconnect_preserves_registry_evidence_without_live_locators():
    row = SimpleNamespace(
        status='ready', storage_backend='s3', storage_binding={'revision': 'old'},
        data_object_key='archives/a.gz', manifest_object_key='archives/a.json',
        data_uri='s3:archives/a.gz', manifest_uri='s3:archives/a.json',
        size_bytes=123, checksum_sha256='old-checksum',
        metadata_json={'storage_locator': {'bucket': 'old'},
                       'supplemental_artifacts': [{'object_key': 'archives/extra'}]},
    )
    assert storage_apply.disconnect_archive_estate([row], epoch=3, actor_id=1) == 1
    assert row.status == 'disconnected'
    assert row.storage_backend is row.storage_binding is None
    assert row.data_uri is row.manifest_uri is row.data_object_key is row.manifest_object_key is None
    assert row.size_bytes == 123 and row.checksum_sha256 == 'old-checksum'
    evidence = row.metadata_json['storage_disconnect']
    assert evidence['original_status'] == 'ready'
    assert evidence['original_binding'] == {'revision': 'old'}
    assert evidence['original_storage_locator'] == {'bucket': 'old'}
    assert evidence['original_supplements'] == [{'object_key': 'archives/extra'}]
    assert 'storage_locator' not in row.metadata_json
    assert 'supplemental_artifacts' not in row.metadata_json


def test_dev_apply_rejects_native_before_lock(monkeypatch):
    monkeypatch.setattr(storage_apply, 'development_report_storage', lambda: False)
    lock = Mock()
    monkeypatch.setattr(storage_apply, 'storage_runtime_pair_lock', lock)
    with pytest.raises(ValueError, match='Development PostgreSQL'):
        storage_apply.apply_dev_cutover(1, 'task')
    lock.assert_not_called()


@pytest.mark.parametrize('ack,generation', [(False, 2), (True, 1)])
def test_dev_apply_rejects_missing_ack_or_stale_actor(monkeypatch, ack, generation):
    actor = SimpleNamespace(id=1, is_active=True, is_external=False, auth_session_version=2,
                            has_permission=lambda _: True)
    job = SimpleNamespace(id=1, requested_by_user_id=1, status='running',
                          payload_json={'epoch': 0, 'backend': 'local', 'revision': None,
                                        'historical_ack': ack, 'auth_generation': generation, 'local_path': '/managed/archive'})
    session = Mock()
    session.get.return_value = actor
    monkeypatch.setattr(storage_apply, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(storage_apply, 'development_report_storage', lambda: True)
    monkeypatch.setattr(storage_apply, 'storage_runtime_pair_lock', lambda *_a, **_kw: nullcontext())
    monkeypatch.setattr(storage_apply, 'require_apply_job', lambda *_a, **_kw: job)
    stage = Mock()
    monkeypatch.setattr(storage_apply, 'stage_transition_intent', stage)
    with pytest.raises(ValueError, match='unqualified'):
        storage_apply.apply_dev_cutover(1, 'task')
    stage.assert_not_called()
    session.rollback.assert_called_once()


def test_dev_apply_failed_proof_rolls_back_before_selection(monkeypatch):
    actor = SimpleNamespace(id=1, is_active=True, is_external=False, auth_session_version=2,
                            has_permission=lambda _: True)
    job = SimpleNamespace(id=1, requested_by_user_id=1, status='running',
                          payload_json={'epoch': 0, 'backend': 'local', 'revision': None,
                                        'historical_ack': True, 'auth_generation': 2, 'local_path': '/managed/archive'})
    session = Mock()
    session.get.return_value = actor
    monkeypatch.setattr(storage_apply, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(storage_apply, 'development_report_storage', lambda: True)
    monkeypatch.setattr(storage_apply, 'storage_runtime_pair_lock', lambda *_a, **_kw: nullcontext())
    monkeypatch.setattr(storage_apply, 'require_apply_job', lambda *_a, **_kw: job)
    monkeypatch.setattr(storage_apply, 'require_transition_quiescence', Mock())
    monkeypatch.setattr(storage_apply, '_locked_state', Mock(return_value=SimpleNamespace(phase='idle', active_source='legacy')))
    monkeypatch.setattr(storage_apply, 'stage_development_archive_local_path', Mock())
    monkeypatch.setattr(storage_apply, 'stage_transition_intent', Mock(return_value=('token', {})))
    monkeypatch.setattr(storage_apply, '_registry_rows', Mock(return_value=[]))
    monkeypatch.setattr(storage_apply, 'stage_requested_target_readiness', Mock(side_effect=ValueError('proof failed')))
    select = Mock()
    monkeypatch.setattr(storage_apply, '_stage_prepared_selection', select)
    with pytest.raises(ValueError, match='proof failed'):
        storage_apply.apply_dev_cutover(1, 'task')
    select.assert_not_called()
    session.commit.assert_not_called()
    session.rollback.assert_called_once()


@pytest.mark.parametrize('domain,peer', [('archive', 'report'), ('report', 'archive')])
def test_shared_managed_directory_boundary_rejects_peer_and_external(tmp_path, domain, peer):
    from flask import Flask

    from app.artifact_storage.local_profile import validate_managed_local_directory

    app = Flask(__name__, instance_path=str(tmp_path))
    managed = tmp_path / 'artifact-storage'
    intended = managed / f'{domain}-uat'
    with app.app_context():
        assert validate_managed_local_directory(str(intended), domain=domain) == intended
        assert not intended.exists()
        for invalid in (managed, managed / peer, tmp_path / 'outside'):
            with pytest.raises(ValueError):
                validate_managed_local_directory(str(invalid), domain=domain)
        managed.mkdir()
        (managed / 'alias').symlink_to(tmp_path)
        with pytest.raises(ValueError):
            validate_managed_local_directory(str(managed / 'alias' / domain), domain=domain)


def test_archive_local_path_change_stages_new_profile_without_copying(tmp_path, monkeypatch):
    from flask import Flask

    from app.artifact_storage import runtime_lock
    from app.artifact_storage.local_profile import local_profile_digest

    app = Flask(__name__, instance_path=str(tmp_path))
    old_root = tmp_path / 'artifact-storage' / 'archive'
    old_root.mkdir(parents=True)
    original = old_root / 'old.json'
    original.write_text('old data')
    revision = 'a' * 32
    profile = SimpleNamespace(root_dir=str(old_root), revision=revision,
                              verified_digest=local_profile_digest('archive', revision, old_root))
    session = Mock()
    session.get.side_effect = [None, SimpleNamespace(active_source='committed', active_backend='s3'), profile]
    session.scalar.return_value = None
    monkeypatch.setattr(storage_apply, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(runtime_lock, 'require_exclusive_runtime_lock', Mock())
    monkeypatch.setattr(storage_apply, 'development_report_storage', lambda: True)
    monkeypatch.setattr(storage_apply, 'stage_operational_activity', Mock())
    intended = tmp_path / 'artifact-storage' / 'archive-uat'
    with app.app_context():
        result = storage_apply.stage_development_archive_local_path(str(intended), actor_id=1)
    assert result is profile
    assert result.root_dir == str(intended) and result.revision != revision
    assert result.verified_digest == local_profile_digest('archive', result.revision, intended)
    assert original.read_text() == 'old data'
    assert list(intended.iterdir()) == []
    session.commit.assert_not_called()
