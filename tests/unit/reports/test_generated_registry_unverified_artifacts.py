from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from app.artifact_storage.runtime_lock import StorageRuntimeBusy
from app.artifact_storage.runtime_state import StorageRuntimeFenced
from app.reports.generated import service


def test_reachable_backend_does_not_imply_report_file_exists(monkeypatch) -> None:
    monkeypatch.setattr(service, '_get_active_storage_backend_name', lambda: 's3')
    monkeypatch.setattr(service, 'get_report_storage_backend_status', lambda _backend: {'reachable': True})
    monkeypatch.setattr(
        service, '_probe_report_file', lambda *_args: (_ for _ in ()).throw(AssertionError('unexpected HEAD'))
    )
    state = service._summarize_report_file_reference('s3:reports/example.pdf')
    assert state['exists'] is False
    assert state['verified'] is False
    assert state['state'] == 'referenced'
    assert (
        service._get_file_state(SimpleNamespace(status='ready', file_path='s3:reports/example.pdf'), state)['label']
        == 'Artifact Referenced'
    )


def test_archived_reference_is_not_presented_as_physically_verified() -> None:
    report = SimpleNamespace(status='archived', file_path='s3:reports/archive.pdf')
    access = {'exists': False, 'verified': False, 'reachable': True, 'state': 'referenced'}
    assert service._get_file_state(report, access)['label'] == 'Archived Reference'


def test_verified_missing_file_remains_a_critical_finding() -> None:
    report = SimpleNamespace(status='ready', file_path='s3:reports/missing.pdf')
    access = {'exists': False, 'reachable': True, 'state': 'missing'}
    assert service._get_file_state(report, access)['label'] == 'Missing File'


def test_unreachable_storage_does_not_impersonate_a_verified_artifact() -> None:
    report = SimpleNamespace(status='ready', file_path='s3:reports/missing.pdf')
    access = {'exists': False, 'verified': False, 'reachable': False, 'state': 'unavailable'}
    assert service._get_file_state(report, access)['label'] == 'Storage Unavailable'


@pytest.mark.parametrize('active, historical', [('local', 's3'), ('s3', 'local'), ('s3', 's3')])
def test_qualified_historical_binding_does_not_inherit_active_readiness(monkeypatch, active, historical):
    monkeypatch.setattr(service, 'storage_runtime_lock', lambda _: nullcontext())
    monkeypatch.setattr(
        service,
        'runtime_selection',
        lambda _: SimpleNamespace(
            source='committed',
            backend=active,
            target_digest='current',
            revision='current',
        ),
    )
    binding = {'revision': 'old', 'target_digest': 'old'}
    monkeypatch.setattr(service, 'require_exact_binding', lambda *args, **kwargs: binding)
    monkeypatch.setattr(
        service, 'get_report_storage_backend_status', lambda *_: pytest.fail('unexpected active readiness')
    )
    access = service._summarize_report_file_reference(f'{historical}:reports/old.pdf', storage_binding=binding)
    assert access['state'] == 'retained_reference'
    assert access['reachable'] is None
    assert access['exists'] is False and access['verified'] is False


def test_unqualified_historical_binding_stays_unavailable(monkeypatch):
    monkeypatch.setattr(service, 'storage_runtime_lock', lambda _: nullcontext())
    monkeypatch.setattr(service, 'runtime_selection', lambda _: SimpleNamespace(source='committed'))

    def deny(*args, **kwargs):
        raise ValueError('unqualified binding')

    monkeypatch.setattr(service, 'require_exact_binding', deny)
    access = service._summarize_report_file_reference('s3:reports/old.pdf', storage_binding={})
    assert access['state'] == 'unavailable'
    assert access['reachable'] is False


@pytest.mark.parametrize(
    'error',
    [
        OSError('fixture filesystem'),
        OperationalError('fixture-query', {}, RuntimeError('fixture-db')),
        StorageRuntimeBusy('fixture busy'),
        StorageRuntimeFenced('fixture fenced'),
    ],
)
def test_bound_reference_dependency_failure_stays_unavailable(monkeypatch, error):
    monkeypatch.setattr(service, 'storage_runtime_lock', lambda _: nullcontext())
    monkeypatch.setattr(service, 'runtime_selection', lambda _: SimpleNamespace(source='committed'))
    monkeypatch.setattr(service, 'require_exact_binding', Mock(side_effect=error))
    state = service._summarize_bound_reference('s3:reports/old.pdf', 's3', 'reports/old.pdf', {})
    assert state == ('unavailable', False)


def test_unexpected_bound_reference_defect_reaches_request_owner(monkeypatch):
    monkeypatch.setattr(service, 'storage_runtime_lock', lambda _: nullcontext())
    monkeypatch.setattr(service, 'runtime_selection', lambda _: SimpleNamespace(source='committed'))
    monkeypatch.setattr(service, 'require_exact_binding', Mock(side_effect=RuntimeError('fixture defect')))
    with pytest.raises(RuntimeError, match='fixture defect'):
        service._summarize_bound_reference('s3:reports/old.pdf', 's3', 'reports/old.pdf', {})
