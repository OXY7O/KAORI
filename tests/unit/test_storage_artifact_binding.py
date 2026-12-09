"""Local qualification and exact artifact reader identity regressions."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import artifact_binding, local_profile, runtime_lock


def test_local_qualification_preserves_existing_files(tmp_path):
    original = tmp_path / 'existing.pdf'
    original.write_bytes(b'old report')
    local_profile._verify_local(tmp_path)
    assert list(tmp_path.iterdir()) == [original]
    assert original.read_bytes() == b'old report'


def test_local_adapter_rejects_symlink_and_traversal(tmp_path):
    root = tmp_path / 'root'
    root.mkdir()
    (root / 'existing').write_text('existing')
    (root / 'alias').symlink_to(root / 'existing')
    backend = local_profile.CommittedLocalStorage(root)
    for key in ('alias', '../outside', '/existing', 'a//b'):
        with pytest.raises(ValueError):
            backend.exists(key)


def test_local_digest_is_domain_specific(tmp_path):
    revision = 'a' * 32
    assert local_profile.local_profile_digest('report', revision, tmp_path) != (
        local_profile.local_profile_digest('archive', revision, tmp_path)
    )


def test_binding_is_non_secret_and_exact(monkeypatch, tmp_path):
    monkeypatch.setattr(artifact_binding, 'require_runtime_lock', Mock())
    row = SimpleNamespace(revision='a' * 32, verified_digest='b' * 64, root_dir=str(tmp_path))
    monkeypatch.setattr(artifact_binding, 'require_local_profile', lambda *_: row)
    (tmp_path / 'report.pdf').write_bytes(b'content')
    binding = artifact_binding.build_artifact_binding(
        'report',
        'local',
        revision=row.revision,
        object_keys=['report.pdf'],
    )
    assert set(binding) == {'schema_version', 'domain', 'backend', 'revision', 'target_digest', 'object_keys'}
    with artifact_binding.open_bound_reader(
        'report',
        'local',
        binding,
        object_keys=['report.pdf'],
        cache_root=tmp_path,
    ) as reader:
        assert reader.exists('report.pdf')
        with pytest.raises(ValueError):
            reader.exists('other.pdf')
        with pytest.raises(RuntimeError):
            reader.delete('report.pdf')
    assert (tmp_path / 'report.pdf').exists()
    with pytest.raises(RuntimeError, match='scope has closed'):
        reader.exists('report.pdf')


@pytest.mark.parametrize(
    'change',
    [
        {'target_digest': 'c' * 64},
        {'revision': 'c' * 32},
        {'domain': 'archive'},
        {'object_keys': ['other.pdf']},
        {'schema_version': True},
        {'backend': 's3'},
    ],
)
def test_binding_mismatch_denied_before_open(monkeypatch, tmp_path, change):
    monkeypatch.setattr(artifact_binding, 'require_runtime_lock', Mock())
    row = SimpleNamespace(revision='a' * 32, verified_digest='b' * 64, root_dir=str(tmp_path))
    monkeypatch.setattr(artifact_binding, 'require_local_profile', lambda *_: row)
    binding = artifact_binding.build_artifact_binding(
        'report',
        'local',
        revision=row.revision,
        object_keys=['report.pdf'],
    )
    factory = Mock()
    monkeypatch.setattr(artifact_binding, 'CommittedLocalStorage', factory)
    with pytest.raises(ValueError):
        with artifact_binding.open_bound_reader(
            'report',
            'local',
            {**binding, **change},
            object_keys=['report.pdf'],
            cache_root=tmp_path,
        ):
            pytest.fail('Mismatched reader opened')
    factory.assert_not_called()


def test_s3_binding_rejects_foreign_prefix(monkeypatch):
    row = SimpleNamespace(prefix='archive', approved_target_digest='b' * 64)
    monkeypatch.setattr(artifact_binding, 'require_custodied_generation', lambda *_: row)
    with pytest.raises(ValueError):
        artifact_binding.build_artifact_binding(
            'archive',
            's3',
            revision='a' * 32,
            object_keys=['report/file'],
        )


def test_reader_denied_without_runtime_ownership(monkeypatch, tmp_path):
    load = Mock()
    monkeypatch.setattr(artifact_binding, 'require_local_profile', load)
    with pytest.raises(runtime_lock.StorageRuntimeBusy):
        with artifact_binding.open_bound_reader(
            'report',
            'local',
            {},
            object_keys=['report.pdf'],
            cache_root=tmp_path,
        ):
            pytest.fail('Reader opened without runtime ownership')
    load.assert_not_called()
