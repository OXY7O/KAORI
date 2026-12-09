"""A saved artifact must be qualified; a read failure must never switch authority."""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from boto3.exceptions import RetriesExceededError
from botocore.exceptions import ClientError
from flask import Flask
from openpyxl import Workbook, load_workbook
from sqlalchemy.exc import OperationalError

from app.artifact_storage.runtime_lock import StorageRuntimeBusy
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.reports.export import service as export
from app.reports.export.xlsx import builder
from app.reports.storage import service as storage
from app.reports.storage.errors import ReportStorageUnavailable


@pytest.fixture
def download(monkeypatch):
    row = SimpleNamespace(
        id=7, status='archived', storage_disconnect=None, storage_binding={'revision': 'old'}, file_path='s3:old.xlsx'
    )
    session = Mock()
    session.get.return_value = row
    bound, legacy = Mock(), Mock()
    monkeypatch.setattr(export, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(export, 'storage_runtime_lock', lambda _: nullcontext())
    monkeypatch.setattr(export, 'build_report_record_download_path', bound)
    monkeypatch.setattr(export, 'report_file_exists', legacy)
    monkeypatch.setattr(export, 'build_report_download_path', legacy)
    with Flask(__name__).app_context():
        yield SimpleNamespace(row=row, session=session, bound=bound, legacy=legacy)


def test_bound_download_returns_qualified_existing_path_without_legacy_fallback(download, tmp_path):
    qualified = tmp_path / 'old.xlsx'
    qualified.write_bytes(b'qualified')
    download.bound.return_value = qualified
    success, _, path = export.get_download_file_path(7)
    assert success and path == qualified
    download.legacy.assert_not_called()


@pytest.mark.parametrize(
    'fault',
    [
        StorageRuntimeBusy('private-marker'),
        StorageRuntimeFenced('private-marker'),
        ReportStorageUnavailable('private-marker'),
        ValueError('private-marker'),
        OSError('private-marker'),
        ClientError({'Error': {'Code': 'AccessDenied', 'Message': 'private-marker'}}, 'GetObject'),
        RetriesExceededError(OSError('private-marker')),
    ],
)
def test_expected_bound_reader_failures_do_not_disclose_details_or_change_reader(download, caplog, fault):
    download.bound.side_effect = fault
    success, message, path = export.get_download_file_path(7)
    assert not success and path is None and 'temporarily unavailable' in message
    assert 'private-marker' not in caplog.text + message
    download.legacy.assert_not_called()


def test_database_download_failure_rolls_back_before_returning_unavailable(download, caplog):
    download.session.get.side_effect = OperationalError('sql-marker', {'param': 'param-marker'}, OSError('offline'))
    success, message, path = export.get_download_file_path(7)
    assert not success and path is None
    download.session.rollback.assert_called_once_with()
    download.bound.assert_not_called()
    assert 'sql-marker' not in message + caplog.text and 'param-marker' not in message + caplog.text


def test_unexpected_bound_reader_error_propagates_without_fallback(download):
    fault = LookupError('implementation defect')
    download.bound.side_effect = fault
    with pytest.raises(LookupError) as caught:
        export.get_download_file_path(7)
    assert caught.value is fault
    download.legacy.assert_not_called()


@pytest.mark.parametrize('is_transport_fault', [True, False])
def test_legacy_backend_readiness_only_changes_on_known_io_failure(monkeypatch, is_transport_fault):
    failure = OSError('cache unavailable') if is_transport_fault else LookupError('implementation defect')
    backend = Mock()
    backend.build_download_path.side_effect = failure
    outage = Mock()
    monkeypatch.setattr(storage, 'build_report_storage_backend', lambda _: backend)
    monkeypatch.setattr(storage, 'mark_report_storage_backend_unavailable', outage)
    with pytest.raises(type(failure)) as caught:
        storage.build_report_download_path('s3:reports/report.xlsx')
    assert caught.value is failure
    if is_transport_fault:
        outage.assert_called_once_with('s3', source='artifact_read_failure')
    else:
        outage.assert_not_called()


def test_xlsx_output_is_replaced_only_after_validation(tmp_path, monkeypatch):
    output = tmp_path / 'inventory.xlsx'
    output.write_bytes(b'old-output')
    workbook = Workbook()
    workbook.active['A1'] = 'new output'

    def validate(scratch):
        assert scratch.parent == tmp_path and scratch != output
        assert output.read_bytes() == b'old-output'
        loaded = load_workbook(scratch, read_only=True)
        try:
            assert loaded.active['A1'].value == 'new output'
        finally:
            loaded.close()

    monkeypatch.setattr(builder, 'validate_inventory_xlsx_artifact', validate)
    builder._save_validated_inventory_workbook(workbook, output)
    assert output.read_bytes().startswith(b'PK')
    assert list(tmp_path.iterdir()) == [output]


@pytest.mark.parametrize('phase,error', [('save', OSError), ('validate', ValueError), ('validate', KeyboardInterrupt)])
def test_xlsx_failure_removes_scratch_without_replacing_existing_output(tmp_path, monkeypatch, phase, error):
    output = tmp_path / 'inventory.xlsx'
    output.write_bytes(b'old-output')
    workbook = Workbook()

    def fail(scratch: Path):
        scratch.write_bytes(b'partial')
        raise error('synthetic failure')

    if phase == 'save':
        monkeypatch.setattr(workbook, 'save', fail)
    else:
        monkeypatch.setattr(builder, 'validate_inventory_xlsx_artifact', fail)
    with pytest.raises(error):
        builder._save_validated_inventory_workbook(workbook, output)
    assert output.read_bytes() == b'old-output'
    assert list(tmp_path.iterdir()) == [output]
