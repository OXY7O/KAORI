"""Historical report probes never infer the active backend or readiness."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError
from flask import Flask
from sqlalchemy.exc import OperationalError

from app.reports.storage import service


@pytest.fixture
def bound_probe(monkeypatch):
    # Binding verification itself is covered by the storage binding contract.
    report = SimpleNamespace(storage_binding={'revision': 'retained'}, file_path='s3:reports/historical.xlsx')
    reader = Mock()
    legacy = Mock(side_effect=AssertionError('must not fall back to active storage'))
    mark_unavailable = Mock(side_effect=AssertionError('must not mutate active readiness'))
    events = []

    @contextmanager
    def lock(domain):
        assert domain == 'report'
        events.append('locked')
        try:
            yield
        finally:
            events.append('unlocked')

    @contextmanager
    def open_reader(domain, backend, binding, *, object_keys, cache_root):
        assert domain == 'report'
        assert backend == 's3'
        assert binding is report.storage_binding
        assert object_keys == ['reports/historical.xlsx']
        assert cache_root.name == 'committed-artifact-cache'
        events.append('opened')
        try:
            yield reader
        finally:
            events.append('closed')

    monkeypatch.setattr(service, 'storage_runtime_lock', lock)
    monkeypatch.setattr(service, 'open_bound_reader', open_reader)
    monkeypatch.setattr(service, 'probe_report_artifact', legacy)
    monkeypatch.setattr(service, 'mark_report_storage_backend_unavailable', mark_unavailable)
    with Flask(__name__).app_context():
        yield report, reader, events
    legacy.assert_not_called()
    mark_unavailable.assert_not_called()


@pytest.mark.parametrize('error', [TypeError('reader defect'), RuntimeError('closed reader defect')])
def test_unexpected_reader_defect_is_not_an_outage(bound_probe, error):
    report, reader, events = bound_probe
    reader.exists.side_effect = error
    with pytest.raises(type(error)) as raised:
        service.probe_report_record(report)
    assert raised.value is error
    assert events == ['locked', 'opened', 'closed', 'unlocked']


@pytest.mark.parametrize(
    'error',
    [
        ClientError({'Error': {'Code': 'AccessDenied', 'Message': 'private-key'}}, 'HeadObject'),
        OSError('private-local-path'),
        ValueError('private-binding-evidence'),
        OperationalError('private-query', {}, RuntimeError()),
        service.StorageRuntimeBusy('private-lock-state'),
        service.StorageRuntimeFenced('private-fence-state'),
    ],
)
def test_known_bound_access_failures_are_safe_and_do_not_invalidate_active_storage(bound_probe, error):
    report, reader, events = bound_probe
    reader.exists.side_effect = error
    result = service.probe_report_record(report)
    assert result['state'] == 'unavailable'
    assert result['exists'] is False
    assert result['reachable'] is False
    assert 'private-' not in repr(result)
    assert events == ['locked', 'opened', 'closed', 'unlocked']


@pytest.mark.parametrize('path', ['S3:reports/historical.xlsx', 'invalid-reference', 13])
def test_noncanonical_bound_reference_fails_closed_without_opening_reader(bound_probe, path):
    report, reader, events = bound_probe
    report.file_path = path
    assert service.probe_report_record(report)['state'] == 'unavailable'
    reader.exists.assert_not_called()
    assert events == []


@pytest.mark.parametrize('exists', [False, True])
def test_qualified_reader_keeps_existing_availability_semantics(bound_probe, exists):
    report, reader, events = bound_probe
    reader.exists.return_value = exists
    result = service.probe_report_record(report)
    assert result['state'] == ('available' if exists else 'missing')
    assert result['exists'] is exists
    assert result['reachable'] is True
    reader.exists.assert_called_once_with('reports/historical.xlsx')
    assert events == ['locked', 'opened', 'closed', 'unlocked']
