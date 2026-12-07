from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OVERVIEW = ROOT / 'app' / 'templates' / 'reports' / 'overview' / 'partials'
OVERVIEW_SERVICE = ROOT / 'app' / 'reports' / 'overview' / 'service.py'
GENERATED_SERVICE = ROOT / 'app' / 'reports' / 'generated' / 'service.py'
STORAGE_SERVICE = ROOT / 'app' / 'reports' / 'storage' / 'service.py'
GENERATED_DETAIL = ROOT / 'app' / 'templates' / 'reports' / 'generated' / 'detail.html'
EXPORT_SERVICE = ROOT / 'app' / 'reports' / 'export' / 'service.py'


def read(path: Path) -> str:
    return path.read_text()


def test_overview_two_large_blocks_keep_visible_operational_icons() -> None:
    posture = read(OVERVIEW / '_reporting_operational_posture.html')
    estate = read(OVERVIEW / '_reporting_estate_capability.html')
    service = read(OVERVIEW_SERVICE)

    assert 'data-lucide="{{ item.icon }}"' in posture
    evidence_tile = read(ROOT / 'app/templates/components/operational_evidence_tile.html')
    assert '{% import "components/operational_evidence_tile.html" as evidence_tile %}' in estate
    assert 'evidence_tile.snapshot(item.label, item.value, item.icon, none, compact=true)' in estate
    assert 'data-lucide="{{ icon }}"' in evidence_tile
    assert "'icon': 'calendar-range'" in service
    assert "'icon': 'chart-no-axes-combined'" in service
    assert 'Reporting Operational Posture' in posture
    assert 'Reporting Domain Coverage' in estate


def test_report_detail_storage_probe_is_failure_tolerant() -> None:
    generated_service = read(GENERATED_SERVICE)
    storage_service = read(STORAGE_SERVICE)

    assert 'def _probe_report_file(' in generated_service
    assert 'return probe_report_artifact(file_path)' in generated_service
    assert 'def probe_report_artifact(' in storage_service
    assert 'parse_report_storage_uri(' in storage_service
    assert 'except Exception:' in storage_service
    assert "'reachable': False" in storage_service
    assert "'state': 'unavailable'" in storage_service
    assert 'current_app.logger.warning(' in storage_service
    assert 'def get_report_artifact_access_notice(' in generated_service
    assert 'Artifact Storage Is Temporarily Unavailable' in generated_service
    assert 'Download is paused to avoid a failed request.' in generated_service


def test_report_detail_renders_friendly_storage_notice_instead_of_raw_error() -> None:
    detail = read(GENERATED_DETAIL)

    assert '{% if payload.artifact_access_notice %}' in detail
    assert 'artifact-storage-unavailable-title' in detail
    assert 'payload.artifact_access_notice.action_label' in detail
    assert 'payload.artifact_access_notice.description' in detail
    assert 'payload.report.storage_reachable' not in detail
    assert 'Traceback' not in detail
    assert 'ClientError' not in detail


def test_report_download_storage_failure_returns_friendly_feedback() -> None:
    service = read(EXPORT_SERVICE)
    download = service.split('def get_download_file_path(', 1)[1].split('def build_report_output_path(', 1)[0]

    assert 'Unable to access report artifact for download.' in download
    assert 'Report storage is temporarily unavailable. Restore storage connectivity and try again.' in download
    for error_type in ('ReportStorageUnavailable', 'StorageRuntimeFenced', 'SQLAlchemyError', 'ClientError', 'OSError'):
        assert error_type in download
    assert 'db.session.rollback()' in download
    assert 'except Exception' not in download
    assert 'exc_info=' not in download


def test_recovery_hero_preserves_reports_identity_and_shared_context() -> None:
    template = read(ROOT / 'app/templates/reports/_unavailable.html')
    hero = template.split('data-kaori-hero-state="degraded"', 1)[1].split('data-reports-recovery-panel', 1)[0]
    for title in ('Overview', 'Generated', 'Storage'):
        assert f'set hero_title = "{title}"' in template
    assert 'page_hero.persistent_metadata(hero_metadata)' in hero
    assert 'page_hero.blocked_context_body(' in hero
    assert 'hero_metrics' in hero
    assert 'Protected Degraded Mode' not in hero
    assert 'Raw Error Hidden' not in hero
    assert 'payload.retry_url' not in hero
    assert 'payload.storage_url' not in hero
    assert 'recovery_context and current_user.has_permission' in template
