from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
STORAGE_SERVICE = ROOT / 'app/reports/storage/service.py'
STORAGE_INTEGRITY = ROOT / 'app/reports/storage/integrity.py'
STORAGE_ROUTES = ROOT / 'app/reports/storage/routes.py'
STORAGE_TEMPLATE = ROOT / 'app/templates/reports/storage/index.html'
GENERATED_SERVICE = ROOT / 'app/reports/generated/service.py'
GENERATED_TEMPLATE = ROOT / 'app/templates/reports/generated/index.html'
EXPORT_SERVICE = ROOT / 'app/reports/export/service.py'
S3_STORAGE = ROOT / 'app/artifact_storage/s3.py'
CONFIG = ROOT / 'app/config/default.py'


def read(path: Path) -> str:
    return path.read_text(encoding='utf-8')


def test_s3_disconnect_is_a_sanitized_cached_state() -> None:
    source = read(STORAGE_SERVICE)

    assert 'def get_report_storage_backend_status(' in source
    assert "'status': 'Disconnected'" in source
    assert "'state': 'unavailable'" in source
    assert "'read_available': False" in source
    assert "'write_available': False" in source
    assert '_PROCESS_STORAGE_STATUS_CACHE' in source
    assert 'REPORT_STORAGE_STATUS_CACHE_SECONDS' in source
    assert 'S3-compatible report storage is configured but unreachable.' in source


def test_storage_page_stays_available_and_shows_reconnect_guidance() -> None:
    route_source = read(STORAGE_ROUTES)
    template = read(STORAGE_TEMPLATE)

    assert 'load_report_storage_workspace(workspace=workspace)' in route_source
    assert 'payload = get_report_storage_payload(workspace=workspace)' in read(STORAGE_SERVICE)
    assert "if not payload['integrity_actions_enabled']:" in route_source
    assert "return redirect(url_for('reports.storage', workspace='integrity'))" in route_source
    assert 'report-storage-connectivity-title' in template
    assert 'Storage Operations' in template
    assert 'data-report-storage-readiness-monitor="true"' in template
    assert 'Verify Connection' in template
    assert "url_for('reports.verify_storage')" in template
    assert 'method="post"' in template
    assert "'Ready' if payload.integrity_actions_enabled else 'Paused'" in template
    assert 'Lifecycle Actions Live in Data Lifecycle' in template
    assert 'Traceback' not in template
    assert 'EndpointConnectionError' not in template


def test_generated_pages_use_safe_probe_and_pause_storage_actions() -> None:
    service = read(GENERATED_SERVICE)
    template = read(GENERATED_TEMPLATE)

    assert 'get_report_storage_backend_status' in service
    assert 'return probe_report_artifact(file_path)' in service
    serialize_report = service.split('def _serialize_report(', 1)[1].split('def _summarize_report_file_reference(', 1)[
        0
    ]
    tree = ast.parse(service)
    serializer = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == '_serialize_report'
    )
    assignments = [
        node
        for node in ast.walk(serializer)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == 'can_generate_artifact' for target in node.targets)
    ]
    assert len(assignments) == 1

    generation_gate = ast.unparse(assignments[0].value)

    assert 'disconnected is None' in generation_gate
    assert "report.status in ['requested', 'failed', 'ready']" in generation_gate
    assert "active_backend_status.get('write_available', False)" in generation_gate
    assert "active_backend_status.get('write_available', False)" in serialize_report
    assert "if not bool(backend_status.get('available', False)):" in service
    assert 'storage-dependent operations follow ' in service
    assert 'the active backend readiness state.' in service
    assert 'download ' in service
    assert 'actions for affected references are paused until storage is restored.' in service
    assert 'data-generated-storage-degraded="true"' in template
    assert 'payload.backend_status.title' in template


def test_generation_fails_before_rendering_when_active_storage_is_down() -> None:
    source = read(EXPORT_SERVICE)

    status_index = source.index('backend_status = get_report_storage_backend_status()')
    renderer_index = source.index('artifact_format.renderer(report, staging_path)')

    assert status_index < renderer_index
    assert "if not bool(backend_status.get('write_available', False)):" in source
    assert 'The report request remains unchanged' in source


def test_s3_client_has_bounded_timeout_and_retry_configuration() -> None:
    storage = read(S3_STORAGE)
    config = read(CONFIG)

    assert "'connect_timeout': max(int(transport.connect_timeout_seconds), 1)" in storage
    assert "'read_timeout': max(int(transport.read_timeout_seconds), 1)" in storage
    assert "'total_max_attempts': max(int(transport.max_attempts), 1)" in storage
    assert 'REPORT_S3_CONNECT_TIMEOUT_SECONDS' in config
    assert 'REPORT_S3_READ_TIMEOUT_SECONDS' in config
    assert 'REPORT_S3_MAX_ATTEMPTS' in config
    assert 'REPORT_STORAGE_STATUS_CACHE_SECONDS' in config


def test_integrity_results_do_not_expose_raw_storage_exception_text() -> None:
    service = read(STORAGE_SERVICE)
    source = read(STORAGE_INTEGRITY)

    assert 'return scan_integrity(' in service
    assert 'cleanup preview' not in service.lower()
    assert "'error': str(" not in service
    assert 'error=str(' not in service

    assert "'error': failure" in source
    assert "return backend_name, False, 'Storage backend was unavailable during this integrity check.'" in source
    assert "invalid_reference = 'Stored report artifact reference is invalid.'" in source
    assert 'except ReportStorageUnavailable:' in source
    assert 'except Exception' not in source
    assert 'str(exc)' not in source
    assert 'cleanup preview' not in source.lower()
    assert "'error': str(" not in source
    assert 'error=str(' not in source


def test_admission_verifier_accepts_canonical_storage_resilience() -> None:
    from scripts import verify_report_storage_resilience

    verify_report_storage_resilience.main()


def test_admission_verifier_rejects_raw_integrity_failure() -> None:
    from scripts import verify_report_storage_resilience

    unsafe = (
        read(STORAGE_INTEGRITY)
        .replace('except ReportStorageUnavailable:', 'except ReportStorageUnavailable as exc:')
        .replace(
            "return backend_name, False, 'Storage backend was unavailable during this integrity check.'",
            'return backend_name, False, str(exc)',
        )
    )
    with pytest.raises(SystemExit, match='must not expose raw S3 exceptions'):
        verify_report_storage_resilience.require_sanitized_integrity_failure(unsafe)
