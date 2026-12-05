"""Committed writer operation ownership and new artifact binding tests."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import runtime_writer
from app.artifact_storage.runtime_state import RuntimeSelection


def test_legacy_selection_cannot_open_committed_writer(monkeypatch):
    monkeypatch.setattr(runtime_writer, 'runtime_selection', lambda *_: RuntimeSelection('legacy', None, None, 0))
    factory = Mock()
    monkeypatch.setattr(runtime_writer, 'require_local_profile', factory)
    with pytest.raises(RuntimeError, match='Committed active'):
        with runtime_writer.open_committed_writer('report'):
            pytest.fail('Legacy opened committed writer')
    factory.assert_not_called()


def test_local_writer_tracks_exact_keys_and_denies_other_reads(monkeypatch, tmp_path):
    selected = RuntimeSelection('committed', 'local', None, 1)
    monkeypatch.setattr(runtime_writer, 'runtime_selection', lambda *_: selected)
    root = tmp_path / 'root'
    root.mkdir()
    source = tmp_path / 'source'
    source.write_bytes(b'artifact')
    row = SimpleNamespace(root_dir=str(root), revision='a' * 32, verified_digest='b' * 64)
    monkeypatch.setattr(runtime_writer, 'require_local_profile', lambda *_: row)
    monkeypatch.setattr(
        runtime_writer,
        'build_artifact_binding',
        lambda domain, backend, **kw: {
            'target_digest': row.verified_digest,
            'object_keys': sorted(kw['object_keys']),
        },
    )
    with runtime_writer.open_committed_writer('report') as writer:
        stored = writer.save_file(source, 'reports/one')
        assert stored.uri == 'local:reports/one'
        assert writer.binding()['object_keys'] == ['reports/one']
        assert writer.build_download_path(stored.object_key).read_bytes() == b'artifact'
        with pytest.raises(ValueError, match='existing object'):
            writer.save_file(source, 'reports/one')
        with pytest.raises(ValueError, match='outside'):
            writer.exists('reports/other')
        with pytest.raises(RuntimeError, match='deletion'):
            writer.delete(stored.object_key)
    with pytest.raises(RuntimeError, match='authority changed'):
        writer.binding()


def test_writer_rejects_changed_binding_target(monkeypatch):
    selection = RuntimeSelection('committed', 's3', 'a' * 32, 2)
    monkeypatch.setattr(runtime_writer, 'runtime_selection', lambda *_: selection)
    monkeypatch.setattr(runtime_writer, 'build_artifact_binding', lambda *a, **kw: {'target_digest': 'c' * 64})
    backend = Mock(backend_name='s3')
    writer = runtime_writer.CommittedWriter('report', selection, 'a' * 32, 'b' * 64, backend, {})
    with pytest.raises(ValueError, match='target changed'):
        writer.binding()


def test_writer_denies_changed_epoch_before_io(monkeypatch, tmp_path):
    selection = RuntimeSelection('committed', 'local', None, 1)
    monkeypatch.setattr(runtime_writer, 'runtime_selection', lambda *_: RuntimeSelection('committed', 'local', None, 2))
    backend = Mock(backend_name='local')
    writer = runtime_writer.CommittedWriter('report', selection, 'a' * 32, 'b' * 64, backend, {})
    with pytest.raises(RuntimeError, match='authority changed'):
        writer.save_file(tmp_path / 'source', 'reports/one')
    backend.save_file.assert_not_called()


def test_writer_rejects_preexisting_object_before_upload(monkeypatch, tmp_path):
    selection = RuntimeSelection('committed', 's3', 'a' * 32, 1)
    monkeypatch.setattr(runtime_writer, 'runtime_selection', lambda *_: selection)
    backend = Mock(backend_name='s3')
    backend.exists.return_value = True
    writer = runtime_writer.CommittedWriter('report', selection, 'a' * 32, 'b' * 64, backend, {'s3_prefix': 'reports'})
    with pytest.raises(ValueError, match='existing object'):
        writer.save_file(tmp_path / 'source', 'one.pdf')
    backend.exists.assert_called_once_with('reports/one.pdf')
    backend.save_file.assert_not_called()
