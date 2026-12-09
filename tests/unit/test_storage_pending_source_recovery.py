"""Exact pending source cleanup is reconciled without retrying other records."""

from asyncio import CancelledError
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.extensions.db import db
from app.models.archive import ArchiveArtifact
from app.models.notification import Notification
from app.models.report import Report
from app.platform_operations.data_lifecycle.retention import report_source_cleanup as cleanup
from app.platform_operations.notifications.service import stage_operational_activity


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


@pytest.mark.parametrize('source_present', [True, False])
def test_interrupted_source_reconciliation_keeps_pending_receipt_before_unlock(pending, monkeypatch, source_present):
    _artifact, _report, backend, _session = pending
    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    db.init_app(app)
    with app.app_context():
        models = (ArchiveArtifact, Report, Notification)
        db.Model.metadata.create_all(bind=db.engine, tables=[model.__table__ for model in models])
        session = db.session()
        monkeypatch.setattr(cleanup, 'db', db)
        _, copies = cleanup._verified_archive_snapshot.return_value
        archive = ArchiveArtifact(
            id='fixture-archive',
            domain='generated_report',
            source_model='Report',
            trigger_type='manual',
            operation_mode='archive_then_delete',
            status='cleanup_partial',
            cutoff_at=datetime.now(UTC),
            record_count=3,
            cleanup_deleted_count=1,
            storage_binding={'revision': 'archive'},
            manifest_checksum_sha256='manifest',
        )
        report = Report(
            id=7,
            name='Fixture',
            report_type='fixture',
            output_format='pdf',
            file_path='local:report.pdf',
            storage_binding={'revision': 'historic'},
        )
        receipt = cleanup._receipt(archive, report, copies[7])
        archive.metadata_json = {cleanup._PENDING: receipt}
        session.add_all([archive, report])
        session.commit()
        cleanup._locked_archive.return_value = archive
        cleanup._locked_report.return_value = report
        backend.exists.side_effect = [source_present, False]
        monkeypatch.setattr(cleanup, 'stage_operational_activity', stage_operational_activity)
        releases = []

        @contextmanager
        def fence(domain):
            try:
                yield
            finally:
                releases.append((domain, session.in_transaction()))

        monkeypatch.setattr(cleanup, 'storage_runtime_lock', fence)
        monkeypatch.setattr(cleanup, 'retention_lock', fence)
        interruption = CancelledError('synthetic interruption after staging reconciliation')

        def interrupt_after_flush():
            session.flush()
            assert cleanup._PENDING not in archive.metadata_json
            assert archive.cleanup_deleted_count == 2
            assert Report.query.count() == 0
            assert Notification.query.one().event_type == 'report_source_cleanup_reconciled'
            raise interruption

        monkeypatch.setattr(session, 'commit', interrupt_after_flush)
        with pytest.raises(CancelledError) as raised:
            cleanup.reconcile_pending_report_source(
                'fixture-archive', SimpleNamespace(name='generated_report'), Mock(), actor_id=1
            )
        assert raised.value is interruption
        assert releases == [('archive', False), ('generated_report', False), ('report', False)]
        assert backend.delete.call_count == int(source_present)
        assert backend.exists.call_count == 2
        assert archive.metadata_json[cleanup._PENDING] == receipt
        assert archive.cleanup_deleted_count == 1
        assert Report.query.count() == 1
        assert Notification.query.count() == 0
