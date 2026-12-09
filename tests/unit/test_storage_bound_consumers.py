"""Bound historical readers must not fall back to the legacy destination."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.platform_operations.data_lifecycle.retention import archive_reader as archive_storage
from app.reports.storage import service as report_storage


def test_report_bound_reader_failure_does_not_fall_back(monkeypatch):
    app = Flask(__name__)
    report = SimpleNamespace(file_path='s3:reports/example.pdf', storage_binding={'revision': 'x'})
    legacy = Mock()
    readiness = Mock()
    monkeypatch.setattr(report_storage, 'build_report_storage_backend', legacy)
    monkeypatch.setattr(report_storage, 'mark_report_storage_backend_unavailable', readiness)
    monkeypatch.setattr(report_storage, 'storage_runtime_lock', lambda *_: nullcontext())
    monkeypatch.setattr(report_storage, 'open_bound_reader', Mock(side_effect=ValueError('Unqualified')))
    with app.app_context():
        result = report_storage.probe_report_record(report)
    assert result['reachable'] is False
    legacy.assert_not_called()
    readiness.assert_not_called()


def test_report_bound_download_uses_exact_reader_and_size(monkeypatch, tmp_path):
    app = Flask(__name__)
    path = tmp_path / 'example.pdf'
    path.write_bytes(b'content')
    report = SimpleNamespace(file_path='s3:reports/example.pdf', file_size_bytes=7, storage_binding={'revision': 'x'})
    backend = Mock()
    backend.stat.return_value.size_bytes = 7
    backend.build_download_path.return_value = path
    factory = Mock(return_value=nullcontext(backend))
    legacy = Mock()
    monkeypatch.setattr(report_storage, 'storage_runtime_lock', lambda *_: nullcontext())
    monkeypatch.setattr(report_storage, 'open_bound_reader', factory)
    monkeypatch.setattr(report_storage, 'build_report_download_path', legacy)
    with app.app_context():
        assert report_storage.build_report_record_download_path(report) == path
        backend.stat.return_value.size_bytes = 8
        with pytest.raises(report_storage.ReportStorageUnavailable):
            report_storage.build_report_record_download_path(report)
    assert factory.call_args.kwargs['object_keys'] == ['reports/example.pdf']
    legacy.assert_not_called()


def _archive():
    return SimpleNamespace(
        storage_backend='s3',
        storage_binding={'revision': 'x'},
        data_object_key='archives/data',
        manifest_object_key='archives/manifest',
        data_uri='s3:archives/data',
        manifest_uri='s3:archives/manifest',
        metadata_json={
            'supplemental_artifacts': [
                {'object_key': 'archives/supplement', 'storage_backend': 's3', 'uri': 's3:archives/supplement'},
            ]
        },
    )


def test_archive_reader_includes_complete_bound_object_set(monkeypatch):
    app = Flask(__name__)
    reader = Mock()
    factory = Mock(return_value=nullcontext(reader))
    legacy = Mock()
    monkeypatch.setattr(archive_storage, 'open_bound_reader', factory)
    monkeypatch.setattr(archive_storage, 'build_artifact_storage_for_backend', legacy)
    artifact = _archive()
    with app.app_context(), archive_storage._open_archive_reader(artifact) as result:
        assert result is reader
    assert factory.call_args.kwargs['object_keys'] == ['archives/data', 'archives/manifest', 'archives/supplement']
    legacy.assert_not_called()


@pytest.mark.parametrize('field,value', [('data_uri', 'local:archives/data'), ('manifest_object_key', None)])
def test_archive_reader_rejects_inconsistent_bound_reference(monkeypatch, field, value):
    artifact = _archive()
    setattr(artifact, field, value)
    factory = Mock()
    monkeypatch.setattr(archive_storage, 'open_bound_reader', factory)
    with pytest.raises(archive_storage.ArchiveVerificationError):
        with archive_storage._open_archive_reader(artifact):
            pytest.fail('Invalid reader opened')
    factory.assert_not_called()


def test_bound_report_noncanonical_uri_is_rejected_before_open(monkeypatch):
    report = SimpleNamespace(file_path='s3:/reports/example.pdf', storage_binding={'revision': 'x'})
    factory = Mock()
    monkeypatch.setattr(report_storage, 'open_bound_reader', factory)
    monkeypatch.setattr(report_storage, 'storage_runtime_lock', lambda *_: nullcontext())
    with pytest.raises(ValueError, match='not canonical'):
        report_storage.build_report_record_download_path(report)
    factory.assert_not_called()
