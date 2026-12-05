"""Exact pending source cleanup is reconciled without retrying other records."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.platform_operations.data_lifecycle.retention import report_source_cleanup as cleanup


@pytest.fixture
def pending(monkeypatch):
    session = Mock(new=[], dirty=[], deleted=[])
    monkeypatch.setattr(cleanup, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(cleanup, 'storage_runtime_lock', lambda *a: nullcontext())
    monkeypatch.setattr(cleanup, 'retention_lock', lambda *a: nullcontext())
    report = SimpleNamespace(id=7, file_path='local:report.pdf', storage_binding={'revision': 'old'})
    artifact = SimpleNamespace(
        id='archive',
        cleanup_deleted_count=1,
        record_count=3,
        storage_binding={'revision': 'archive'},
        manifest_checksum_sha256='manifest',
        metadata_json={},
    )
    item = {'object_key': 'copy.pdf', 'checksum_sha256': 'copy', 'size_bytes': 4}
    artifact.metadata_json[cleanup._PENDING] = cleanup._receipt(artifact, report, item)
    monkeypatch.setattr(cleanup, '_locked_archive', Mock(return_value=artifact))
    monkeypatch.setattr(cleanup, '_verified_archive_snapshot', Mock(return_value=({7: {}}, {7: item})))
    monkeypatch.setattr(cleanup, '_locked_report', Mock(return_value=report))
    monkeypatch.setattr(cleanup, '_require_snapshot', Mock())
    monkeypatch.setattr(cleanup, '_verify_source', Mock())
    monkeypatch.setattr(cleanup, 'stage_operational_activity', Mock())
    backend = Mock()
    monkeypatch.setattr(cleanup, '_source', lambda *a: nullcontext((backend, 'report.pdf')))
    return artifact, report, backend, session


@pytest.mark.parametrize('source_present', [True, False])
def test_exact_receipt_recovers_present_or_already_absent_source(pending, source_present):
    artifact, report, backend, session = pending
    backend.exists.side_effect = [source_present, False]
    result = cleanup.reconcile_pending_report_source(
        'archive',
        SimpleNamespace(name='generated_report'),
        Mock(),
        actor_id=1,
    )
    assert result['cleanup_deleted_count'] == 2
    assert result['status'] == 'cleanup_partial'
    assert cleanup._PENDING not in artifact.metadata_json
    assert backend.delete.call_count == int(source_present)
    assert cleanup._verify_source.call_count == int(source_present)
    session.delete.assert_called_once_with(report)
    session.commit.assert_called_once()


def test_changed_binding_denies_recovery(pending):
    artifact, report, backend, session = pending
    report.storage_binding = {'revision': 'different'}
    with pytest.raises(ValueError):
        cleanup.reconcile_pending_report_source(
            'archive',
            SimpleNamespace(name='generated_report'),
            Mock(),
            actor_id=1,
        )
    backend.delete.assert_not_called()
    session.delete.assert_not_called()
    session.commit.assert_not_called()
    session.rollback.assert_called_once()
    assert cleanup._PENDING in artifact.metadata_json
