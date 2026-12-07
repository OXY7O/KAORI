from pathlib import Path

import pytest
from flask import Flask

from app.reports.storage import health, service, tasks
from app.reports.storage.openbao_credentials import ReportOpenBaoCredentialError


def test_lightweight_local_readiness_never_scans_artifact_tree(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(health, 'get_local_storage_root_path', lambda: tmp_path)
    monkeypatch.setattr(health, 'get_render_staging_path', lambda: tmp_path)
    monkeypatch.setattr(health, 'get_download_cache_path', lambda: tmp_path)
    monkeypatch.setattr(health, 'is_path_writable', lambda _path: True)

    def forbidden(_path):
        raise AssertionError('recursive artifact walk is forbidden on readiness reads')

    monkeypatch.setattr(health, 'count_files_safe', forbidden)
    monkeypatch.setattr(health, 'sum_files_size_safe', forbidden)

    result = health.build_local_storage_health(include_artifact_inventory=False)
    assert result['root_exists'] is True
    assert result['root_writable'] is True
    assert 'reports_file_count' not in result
    assert 'reports_total_size' not in result


@pytest.mark.parametrize('credential_failure', [True, False])
def test_readiness_distinguishes_credential_failure_from_connection_failure(monkeypatch, credential_failure):
    app = Flask(__name__)
    error = ReportOpenBaoCredentialError('synthetic-private-value') if credential_failure else ConnectionError()
    monkeypatch.setattr(service, 'runtime_status_selection', lambda _domain: None)
    monkeypatch.setattr(service, 'get_storage_config_fingerprint', lambda _backend: 'synthetic')
    monkeypatch.setattr(service, 'build_s3_storage_health', lambda: {'configuration_complete': True})
    monkeypatch.setattr('app.artifact_storage.service.storage_credential_source', lambda _domain: 'openbao')
    monkeypatch.setattr(service.storage_check, 'get_stale_shared_storage_status', lambda _backend: None)
    monkeypatch.setattr(service.storage_check, 'request_readiness_fallback', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(service, '_cache_storage_status', lambda _backend, status, **_kwargs: status)

    def fail(_backend):
        raise error

    monkeypatch.setattr(service, 'build_report_storage_backend', fail)
    with app.app_context():
        status = service.get_report_storage_backend_status('s3', force=True)
    assert status['available'] is False
    assert status['read_available'] is False
    assert status['write_available'] is False
    assert status['state'] == ('misconfigured' if credential_failure else 'unavailable')
    assert status['status'] == ('Needs Review' if credential_failure else 'Disconnected')
    if credential_failure:
        assert status['write_verification_required'] is True
        assert 'OpenBao' in status['description']
        assert tasks._failure_evidence(error)['failure_class'] == 'credential_source_unqualified'
        assert 'synthetic-private-value' not in str(tasks._failure_evidence(error))
        assert 'synthetic-private-value' not in str(status)


@pytest.fixture
def legacy_s3_probe(monkeypatch):
    app = Flask(__name__)
    publications = []
    monkeypatch.setattr(service, 'runtime_status_selection', lambda _domain: None)
    monkeypatch.setattr(service, 'get_storage_config_fingerprint', lambda _backend: 'synthetic')
    monkeypatch.setattr(service, 'build_s3_storage_health', lambda: {'configuration_complete': True})
    monkeypatch.setattr('app.artifact_storage.service.storage_credential_source', lambda _domain: 'env')
    monkeypatch.setattr(service.storage_check, 'get_stale_shared_storage_status', lambda _backend: None)
    monkeypatch.setattr(service.storage_check, 'request_readiness_fallback', lambda *_args, **_kwargs: None)

    def publish(_backend, status, **_kwargs):
        publications.append(status)
        return status

    monkeypatch.setattr(service, '_cache_storage_status', publish)

    def probe(error, *, construction=False):
        def fail(*_args):
            raise error

        class Backend:
            test_connection = fail

        monkeypatch.setattr(service, 'build_report_storage_backend', fail if construction else lambda _: Backend())
        with app.app_context():
            return service.get_report_storage_backend_status('s3', force=True)

    return probe, publications


@pytest.mark.parametrize('construction', [True, False])
def test_unexpected_s3_probe_defect_does_not_publish_outage(legacy_s3_probe, construction):
    probe, publications = legacy_s3_probe
    failure = TypeError('synthetic-programming-defect')
    with pytest.raises(TypeError) as raised:
        probe(failure, construction=construction)
    assert raised.value is failure
    assert publications == []


def test_s3_probe_logs_sanitized_connection_failure(legacy_s3_probe, caplog):
    probe, publications = legacy_s3_probe
    status = probe(ConnectionError('synthetic-private-endpoint-diagnostic'))
    assert status['state'] == 'unavailable'
    assert status['read_available'] is False
    assert status['write_available'] is False
    assert publications == [status]
    assert 'configured but unreachable' in caplog.text
    assert 'synthetic-private-endpoint-diagnostic' not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_database_pair_qualification_failure_does_not_publish_outage(legacy_s3_probe, monkeypatch, caplog):
    from app.artifact_storage import database_cutover

    probe, publications = legacy_s3_probe

    def fail(*_args, **_kwargs):
        raise ValueError('synthetic-private-database-diagnostic')

    monkeypatch.setattr(database_cutover, '_selected_row', fail)
    with pytest.raises(database_cutover.DatabaseStorageCredentialUnavailable) as raised:
        database_cutover.resolve_database_pair('report')
    assert 'synthetic-private-database-diagnostic' not in str(raised.value)
    assert raised.value.__suppress_context__
    status = probe(raised.value, construction=True)
    assert status['state'] == 'misconfigured'
    assert status['read_available'] is False
    assert status['write_available'] is False
    assert publications == [status]
    assert 'synthetic-private-database-diagnostic' not in caplog.text


@pytest.mark.parametrize('error_class', [service.StorageRuntimeBusy, service.StorageRuntimeFenced])
def test_s3_legacy_probe_stays_fail_closed_if_runtime_changes(legacy_s3_probe, error_class):
    probe, publications = legacy_s3_probe
    status = probe(error_class('legacy adapter no longer available'), construction=True)
    assert status['read_available'] is False
    assert status['write_available'] is False
    assert publications == [status]
