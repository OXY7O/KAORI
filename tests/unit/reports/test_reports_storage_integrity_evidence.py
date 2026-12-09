from types import SimpleNamespace
from unittest.mock import Mock

from flask import Flask

from app.extensions.db import db
from app.reports.storage import integrity, service
from app.reports.storage.errors import ReportStorageUnavailable
from app.reports.storage.service import build_storage_integrity_presentation


def test_scan_evidence_is_exposed_in_template_schema():
    result = build_storage_integrity_presentation(
        {'checked_count': 2, 'total_reference_count': 3, 'available_count': 2, 'missing_count': 0, 'error_count': 0}
    )
    assert (result['checked'], result['available'], result['missing'], result['errors']) == (2, 2, 0, 0)
    assert result['status'] == 'Partial Coverage'
    assert result['is_limited']
    assert result['tone'] == 'warning'


def test_zero_and_missing_reference_states_are_not_green():
    empty = build_storage_integrity_presentation({'checked_count': 0, 'total_reference_count': 0})
    assert empty['status'] == 'No References' and empty['tone'] == 'unknown'
    missing = build_storage_integrity_presentation({'checked_count': 1, 'total_reference_count': 1, 'missing_count': 1})
    assert missing['status'] == 'Missing Artifacts' and missing['tone'] == 'critical'


def test_integrity_scan_sanitizes_storage_exception(monkeypatch):
    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
    db.init_app(app)

    private_detail = 'synthetic-private-storage-error'
    report = SimpleNamespace(
        id=1,
        name='Synthetic Report',
        file_path='s3://reports/example.pdf',
        storage_binding=None,
    )
    session = Mock()
    session.scalar.return_value = 1
    session.execute.return_value.scalars.return_value.all.return_value = [report]
    monkeypatch.setattr(integrity, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(service, 'parse_report_storage_uri', lambda _uri: ('s3', 'reports/example.pdf'))
    failed_reader = Mock(side_effect=ReportStorageUnavailable(private_detail))
    monkeypatch.setattr(service, 'report_file_exists', failed_reader)

    with app.app_context():
        result = service.scan_report_storage_integrity()

    failed_reader.assert_called_once_with(report.file_path)
    assert result['checked_count'] == 1
    assert result['error_count'] == 1
    assert result['available_count'] == 0
    assert result['missing_count'] == 0
    assert result['is_healthy'] is False
    assert result['error_samples'][0]['error'] == 'Storage backend was unavailable during this integrity check.'
    assert private_detail not in str(result)
