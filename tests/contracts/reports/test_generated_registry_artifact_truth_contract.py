from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parents[3]


def test_registry_is_metadata_first_and_does_not_claim_existence() -> None:
    src = (ROOT / 'app/reports/generated/service.py').read_text()
    page = (ROOT / 'app/templates/reports/generated/index.html').read_text()
    assert "'exists': False," in src
    assert "artifact_access.get('verified') is False" in src
    assert "'label': 'Artifact Referenced' if report.status == 'ready' else 'Archived Reference'" in src
    assert 'get_report_storage_backend_status(backend_name)' in src
    assert 'verify_artifact=False' in src
    assert "artifact_access.get('state') == 'referenced'" in src
    assert "report.artifact_access.state in ['referenced', 'retained_reference']" in page
    assert 'Reference Not Verified' not in page


def test_detail_keeps_exact_per_artifact_probe_and_authoritative_download() -> None:
    src = (ROOT / 'app/reports/generated/service.py').read_text()
    assert '_probe_report_file(report.file_path)' in src
    assert "if bool(artifact_access.get('verified', verify_artifact))" in src
    assert "report.status == 'archived' and bool(artifact_access['reachable']) and file_exists" in src


@pytest.mark.parametrize(
    'state, exists, status, expected',
    [
        ('unavailable', False, 'ready', 'Storage Unavailable'),
        ('disconnected', False, 'ready', 'Storage Disconnected'),
        ('referenced', False, 'ready', 'S3-Compatible Storage'),
        ('retained_reference', False, 'ready', 'S3-Compatible Storage'),
        ('not_generated', False, 'ready', 'No Retained Artifact'),
        ('not_generated', False, 'queued', 'Artifact Pending'),
        ('available', True, 'ready', 'S3-Compatible Storage'),
    ],
)
def test_registry_artifact_cell_distinguishes_unavailable_from_absent(state, exists, status, expected):
    page = (ROOT / 'app/templates/reports/generated/index.html').read_text()
    start = page.index('<div class="min-w-[9rem]">')
    end = page.index('</td>', start)
    cell = page[start:end]
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    template = env.from_string('{% import "components/table_label.html" as table_label %}' + cell)
    html = template.render(
        report={
            'output_format': 'PDF',
            'artifact_access': {'state': state},
            'file_state': {
                'label': 'Storage Disconnected' if state == 'disconnected' else 'Storage Unavailable',
                'tone': 'gray' if state == 'disconnected' else 'amber',
            },
            'file_exists': exists,
            'raw_status': status,
            'file_size': '128 KB',
            'storage_backend_label': 'S3-Compatible Storage',
        }
    )
    assert expected in html
    assert ('data-generated-artifact-unavailable' in html) is (state == 'unavailable')
    if state == 'disconnected':
        assert 'data-generated-artifact-disconnected' in html
        assert 'Previous S3 Storage' in html
        assert 'No Retained Artifact' not in html
    if state == 'unavailable':
        assert 'bg-status-warning-soft' in html
        assert '128 KB' in html
        assert 'S3-Compatible Storage' in html
        assert 'No Retained Artifact' not in html
        assert 'Reference Not Verified' not in html
    if state in {'referenced', 'retained_reference'}:
        assert '128 KB · S3-Compatible Storage' in html
        assert 'Reference Not Verified' not in html
    assert 'status_indicator_label(report.status, report.status_tone' in page
    assert 'if report.can_download_artifact' in page


def test_historical_reconnect_detail_uses_exact_worker_result_and_no_destination_inputs():
    detail = (ROOT / 'app/templates/reports/generated/detail.html').read_text()
    assert 'Restore Historical Access' in detail
    assert 'name="reconnect_scope"' in detail
    assert 'name="reader_access_key"' in detail
    assert 'name="reader_secret_key"' in detail
    assert 'Historical Recovery In Progress' in detail
    assert 'Historical Access Restored' in detail
    assert 'Historical Recovery Incomplete' in detail
    assert 'historical_job=payload.historical_reconnect_job.id' in detail
    assert 'Verify &amp; Restore Access' in detail
