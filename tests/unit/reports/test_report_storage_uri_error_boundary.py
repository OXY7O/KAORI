"""Report storage integrity must distinguish malformed URIs from unexpected failures."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from sqlalchemy.exc import OperationalError

from app.artifact_storage.base import ArtifactStorageInvalidKey
from app.reports.storage import integrity, tasks
from app.reports.storage import service as report_storage
from app.reports.storage.errors import ReportStorageUnavailable


class _Rows:
    def __init__(self, reports: list[SimpleNamespace]) -> None:
        self.reports = reports

    def scalars(self) -> _Rows:
        return self

    def all(self) -> list[SimpleNamespace]:
        return self.reports


class _Session:
    def __init__(self, reports: list[SimpleNamespace]) -> None:
        self.reports = reports

    def scalar(self, _statement: object) -> int:
        return len(self.reports)

    def execute(self, _statement: object) -> _Rows:
        return _Rows(self.reports)


@pytest.fixture(autouse=True)
def _storage_runtime_context():
    from flask import Flask

    from app.extensions.db import db

    app = Flask(__name__)
    app.config.update(
        TESTING=True,
        SQLALCHEMY_DATABASE_URI='sqlite+pysqlite:///:memory:',
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
    )

    db.init_app(app)

    with app.app_context():
        try:
            yield
        finally:
            db.session.remove()
            db.engine.dispose()


def _mock_report_query(monkeypatch: pytest.MonkeyPatch, uri: str) -> None:
    reports = [
        SimpleNamespace(
            id=9,
            name='Report fixture',
            file_path=uri,
            storage_binding=None,
        )
    ]

    monkeypatch.setattr(
        integrity,
        'db',
        SimpleNamespace(session=_Session(reports)),
    )


def test_invalid_storage_uri_is_unknown_and_cannot_be_healthy(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_report_query(monkeypatch, 'not-a-storage-uri')

    reader = Mock(side_effect=AssertionError('Invalid references cannot use storage'))
    monkeypatch.setattr(report_storage, 'report_file_exists', reader)
    result = report_storage.scan_report_storage_integrity()

    assert result['checked_count'] == 1
    assert result['backend_counts'] == {'local': 0, 's3': 0, 'unknown': 1}
    assert result['error_count'] == 1
    assert result['error_samples'][0]['backend'] == 'unknown'
    assert 'invalid' in result['error_samples'][0]['error']
    reader.assert_not_called()
    assert not result['is_healthy']


def test_valid_local_storage_uri_remains_available(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_report_query(monkeypatch, 'local:reports/valid.pdf')
    monkeypatch.setattr(report_storage, 'report_file_exists', lambda _uri: True)

    result = report_storage.scan_report_storage_integrity()

    assert result['backend_counts'] == {'local': 1, 's3': 0, 'unknown': 0}
    assert result['available_count'] == 1
    assert result['error_count'] == 0
    assert result['is_healthy']


def test_unexpected_uri_parser_defect_is_not_silently_classified(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_report_query(monkeypatch, 'local:reports/valid.pdf')

    def unexpected_parser(_uri: str) -> tuple[str, str]:
        raise RuntimeError('Unexpected report storage parser failure')

    monkeypatch.setattr(report_storage, 'parse_report_storage_uri', unexpected_parser)

    with pytest.raises(RuntimeError, match='Unexpected report storage parser failure'):
        report_storage.scan_report_storage_integrity()


def _legacy_backend(monkeypatch, fault):
    backend = Mock()
    backend.exists.side_effect = fault
    readiness = Mock()
    monkeypatch.setattr(report_storage, 'get_report_storage_backend_status', lambda _: {'reachable': True})
    monkeypatch.setattr(report_storage, 'build_report_storage_backend', lambda _: backend)
    monkeypatch.setattr(report_storage, 'mark_report_storage_backend_unavailable', readiness)
    return backend, readiness


def test_invalid_scoped_key_is_an_error_without_marking_backend_unavailable(monkeypatch):
    _mock_report_query(monkeypatch, 'local:reports/example.pdf')
    backend, readiness = _legacy_backend(monkeypatch, ArtifactStorageInvalidKey('internal key marker'))
    result = report_storage.scan_report_storage_integrity()
    assert result['error_count'] == 1 and result['missing_count'] == 0
    assert 'invalid' in result['error_samples'][0]['error']
    assert 'internal key marker' not in repr(result)
    backend.exists.assert_called_once_with('reports/example.pdf')
    readiness.assert_not_called()


def test_storage_transport_error_is_unavailable_without_raw_diagnostics(monkeypatch, caplog):
    _mock_report_query(monkeypatch, 'local:reports/example.pdf')
    _, readiness = _legacy_backend(monkeypatch, OSError('raw transport marker'))
    result = report_storage.scan_report_storage_integrity()
    assert result['error_count'] == 1 and result['missing_count'] == 0
    assert 'unavailable' in result['error_samples'][0]['error']
    assert 'raw transport marker' not in repr(result) + caplog.text
    readiness.assert_called_once_with('local')


def test_expected_record_error_does_not_suppress_sibling_evidence(monkeypatch):
    rows = [
        SimpleNamespace(id=1, name='One', file_path='local:one.pdf', storage_binding=None),
        SimpleNamespace(id=2, name='Two', file_path='local:two.pdf', storage_binding=None),
    ]
    monkeypatch.setattr(integrity, 'db', SimpleNamespace(session=_Session(rows)))
    reader = Mock(side_effect=[ReportStorageUnavailable('private marker'), True])
    monkeypatch.setattr(report_storage, 'report_file_exists', reader)
    result = report_storage.scan_report_storage_integrity()
    assert (result['checked_count'], result['available_count'], result['error_count']) == (2, 1, 1)
    assert not result['is_healthy']
    assert 'private marker' not in repr(result)
    assert reader.call_args_list == [call('local:one.pdf'), call('local:two.pdf')]


@pytest.mark.parametrize('fault_type', [RuntimeError, ValueError])
def test_unexpected_legacy_reader_defect_aborts_scan_without_backend_health_mutation(monkeypatch, fault_type):
    _mock_report_query(monkeypatch, 'local:reports/example.pdf')
    fault = fault_type('implementation defect')
    _, readiness = _legacy_backend(monkeypatch, fault)
    with pytest.raises(fault_type) as captured:
        report_storage.scan_report_storage_integrity()
    assert captured.value is fault
    readiness.assert_not_called()


@pytest.mark.parametrize('phase', ['scan', 'success_feedback'])
def test_worker_rolls_back_incomplete_scan_but_does_not_reclassify_completed_scan(monkeypatch, phase):
    order = Mock()
    order.scan.return_value = {'checked_count': 1, 'is_healthy': True}
    fault = OperationalError('fixture statement', {}, OSError('fixture database unavailable'))
    if phase == 'scan':
        order.scan.side_effect = fault
    else:
        order.feedback.side_effect = fault
    monkeypatch.setattr(tasks, 'db', SimpleNamespace(session=order.session))
    monkeypatch.setattr(tasks, 'JobExecutionContext', lambda *_: order.lifecycle)
    monkeypatch.setattr(tasks, 'get_configured_storage_backend_name', lambda: 's3')
    monkeypatch.setattr(tasks, 'get_storage_config_fingerprint', lambda _: 'fixture')
    monkeypatch.setattr(tasks, 'scan_report_storage_integrity', order.scan)
    monkeypatch.setattr(tasks, 'record_operational_activity', order.feedback)
    task = tasks.scan_report_storage_integrity_task
    task.push_request(id='task-fixture')
    try:
        with pytest.raises(OperationalError) as captured:
            task.run(backend_name='s3', config_fingerprint='fixture', requested_by_user_id=1)
    finally:
        task.pop_request()
    assert captured.value is fault
    order.scan.assert_called_once_with(max_items=500)
    order.feedback.assert_called_once()
    if phase == 'scan':
        assert order.mock_calls[-3] == call.session.rollback()
        order.lifecycle.fail.assert_called_once()
        order.lifecycle.succeed.assert_not_called()
        assert order.feedback.call_args.kwargs['event_type'] == 'report_storage_integrity_scan_failed'
    else:
        order.session.rollback.assert_not_called()
        order.lifecycle.fail.assert_not_called()
        order.lifecycle.succeed.assert_called_once()
        assert order.feedback.call_args.kwargs['event_type'] == 'report_storage_integrity_scan_completed'
