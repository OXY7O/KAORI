from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SERVICE = ROOT / 'app/reports/generated/service.py'
DETAIL = ROOT / 'app/templates/reports/generated/detail.html'
REGISTRY = ROOT / 'app/templates/reports/generated/index.html'


def read(path: Path) -> str:
    return path.read_text(encoding='utf-8')


def test_generated_detail_uses_operational_dossier_hierarchy() -> None:
    template = read(DETAIL)

    assert 'data-generated-report-detail="operational-dossier-v5"' in template
    assert 'data-generated-detail-block="report-overview"' in template
    assert 'data-generated-detail-block="generation-evidence"' in template
    assert 'data-generated-detail-report-actions="true"' in template
    assert 'data-generated-detail-polish="professional-v1"' in template
    assert 'data-report-overview-grid="true"' in template
    assert 'data-report-overview-layout="balanced-dossier"' in template
    assert 'data-generated-evidence-layout="stacked-bands-v2"' in template
    assert 'data-generated-detail-actions-embedded="true"' in template

    assert 'Report Overview' in template
    assert 'Report Context' in template
    assert 'Governed Evidence Scope' in template
    assert 'Artifact Delivery' in template
    assert 'Technical Storage Reference' in template
    assert 'View Storage Reference' in template
    assert 'View retained storage URI and object key.' in template
    assert 'without expanding the delivery panel' not in template
    assert 'Storage Reference' in template
    assert 'Generation & Evidence' in template
    assert 'Latest Generation Attempt' in template
    assert 'Persisted Report Definition' in template
    assert 'Governed Evidence Scope' in template
    assert 'data-generated-detail-report-actions="true"' in template

    for old_label in [
        'Artifact Record',
        'Generation Timeline',
        'Report Content & Evidence',
        'Lifecycle Actions',
    ]:
        assert old_label not in template


def test_generated_detail_regeneration_state_keeps_artifact_and_attempt_separate() -> None:
    template = read(DETAIL)

    assert 'data-generated-detail-regeneration-state="active-retained"' in template
    assert 'data-generated-detail-regeneration-state="failed-retained"' in template
    assert 'Generation In Progress' in template
    assert 'Latest Generation Failed' in template
    assert 'Verified Artifact Available' in template
    assert 'The verified artifact remains available while the latest generation attempt is running.' in template
    assert (
        'The latest attempt failed, but the previously verified artifact is still available for download.' in template
    )
    assert 'Artifact availability is evaluated independently from the latest generation attempt.' in template
    assert 'data-generated-detail-actions-embedded="true"' in template


def test_generated_detail_visible_labels_follow_title_case_standard() -> None:
    template = read(DETAIL)
    service = read(SERVICE)

    required_title_case = [
        'Generated Report',
        'Delivery Posture',
        'Report Status',
        'Report Context',
        'Governed Evidence Scope',
        'Artifact Delivery',
        'Generation & Evidence',
        'Latest Generation Attempt',
        'Persisted Report Definition',
        'Governed Evidence Scope',
        'Registry',
    ]
    for label in required_title_case:
        assert label in template

    formatter = read(ROOT / 'app/reports/generated/presentation_formatters.py')
    assert '_format_period(' in service
    assert "'24h': 'Last 24 Hours'" in formatter
    assert "'7d': 'Last 7 Days'" in formatter
    assert "'30d': 'Last 30 Days'" in formatter
    assert "'90d': 'Last 90 Days'" in formatter
    assert "'month': 'This Month'" in formatter

    for label in [
        'Storage Unavailable',
        'Missing File',
        'File Path Missing',
        'Archived Artifact',
        'Archived Artifact Missing',
        'Archived Without Artifact',
        'Not Available',
        'Not Generated',
    ]:
        assert label in service


def test_generated_detail_generation_evidence_actions_use_single_desktop_row() -> None:
    template = read(DETAIL)

    assert 'data-generated-detail-header-layout="single-row-desktop"' in template
    assert 'data-generated-detail-report-actions="true"' in template
    assert 'data-generated-detail-action-row="desktop-nowrap"' in template
    assert 'data-generated-detail-status-placement="identity"' in template
    assert 'Manage report execution, evidence, lifecycle, and operator actions.' in template
    assert '>Registry<' in template.replace('\n', '').replace('    ', '')
    assert '{{ payload.report.generate_artifact_label }}' in template
    assert 'Generate New Revision' in read(SERVICE)
    assert 'Retry with Latest Data' in read(SERVICE)
    assert 'It does not reproduce the original data.' in template
    assert '<span data-operation-submit-label>Archive</span>' in template
    assert '<span data-operation-submit-label>Restore</span>' in template
    assert 'xl:flex-nowrap' in template
    assert 'xl:shrink-0' in template
    assert 'whitespace-nowrap' in template
    assert 'xl:max-w-[360px]' not in template
    assert 'xl:flex-1' in template


def test_generated_detail_lifecycle_and_actions_remain_single_click_safe() -> None:
    template = read(DETAIL)

    assert "('01', 'Requested'" in template
    assert "('02', 'Queued'" in template
    assert "('03', 'Started'" in template
    assert "('04', 'Completed'" in template
    assert 'data-generation-lifecycle="true"' in template
    assert 'data-generated-detail-latest-attempt-panel="true"' in template
    assert 'data-generated-detail-definition-panel="true"' in template
    assert 'data-generated-detail-actions-embedded="true"' in template
    assert 'id="report-actions"' in template

    assert 'data-loading-label="Queueing Generation..."' in template
    assert 'data-loading-label="Archiving Report..."' in template
    assert 'data-loading-label="Restoring Report..."' in template
    assert template.count('data-operation-submit') >= 3
    assert template.count('data-operation-submit-label') >= 3

    assert 'xl:grid-cols-[minmax(0,1fr)_380px]' not in template
    assert 'lg:divide-x lg:divide-outline-subtle' not in template
    assert 'data-report-context="true"' in template
    assert 'data-artifact-delivery-panel="true"' in template
    assert '{% import "integrations/components/_record_detail_modal.html" as record_detail_modal %}' in template
    assert 'record_detail_modal.render(' in template
    assert "size='standard'" in template
    assert 'data-kaori-dialog-open' in template
    assert 'data-dialog-target="{{ storage_reference_modal_id }}"' in template
    assert 'data-generated-storage-reference-modal="true"' in template
    assert 'data-storage-reference-handoff="true"' in template
    assert 'data-storage-reference-technical-evidence="true"' in template
    assert '<details class="group mt-4' not in template
    assert 'data-generated-attempt-interpretation="true"' in template
    assert 'Artifact and Attempt Are Independent' in template
    assert 'data-generated-definition-workspace="true"' in template
    assert 'data-generated-definition-sections="true"' in template
    assert 'data-generated-definition-scope-section="true"' in template
    assert 'data-generated-definition-scope="true"' in template
    assert 'data-generated-definition-governance="true"' in template
    assert "status_indicator_label('Archived', 'warning')" not in template
    assert 'data-generated-detail-primary-action="restore"' in template
    assert 'data-generated-detail-primary-action="download"' in template
    assert 'bg-rose-' not in template
    assert 'bg-emerald-' not in template


def test_storage_reference_uses_shared_native_modal_and_attempt_layout_has_no_dead_column() -> None:
    template = read(DETAIL)

    assert 'storage_reference_modal_id' in template
    assert 'View Storage Reference' in template
    assert 'aria-haspopup="dialog"' in template
    assert 'data-generated-storage-reference-open' in template
    assert 'Generated Report Storage Evidence' in template
    assert 'Artifact Delivery Context' in template
    assert 'Technical Reference' in template
    assert 'Reference Boundary' in template
    assert 'Storage URI' in template
    assert 'Object Key' in template

    # Attempt evidence is a full-width horizontal band; persisted definition follows below.
    assert 'data-generated-evidence-layout="stacked-bands-v2"' in template
    assert 'data-generated-evidence-columns="true"' not in template
    assert 'xl:border-r xl:border-outline-subtle xl:pb-0 xl:pr-7' not in template
    assert 'Artifact availability is evaluated independently from the latest generation attempt.' in template
    assert 'xl:grid-cols-[minmax(0,1.1fr)_minmax(320px,0.9fr)]' not in template
    assert 'sm:grid-cols-2 xl:grid-cols-4' in template


def test_registry_report_identity_has_domain_icon_and_service_mapping() -> None:
    template = read(REGISTRY)
    service = read(SERVICE)

    assert 'data-generated-report-identity="true"' in template
    assert 'data-generated-report-icon="{{ report.report_icon }}"' in template
    assert 'data-lucide="{{ report.report_icon }}"' in template
    assert "'report_icon': _get_report_visual_icon(report.report_type)" in service
    formatters = read(ROOT / 'app/reports/generated/presentation_formatters.py')
    assert 'from app.reports.generated.presentation_formatters import (' in service
    assert '    _get_report_visual_icon,' in service
    assert 'def _get_report_visual_icon(value: str) -> str:' in formatters
    assert "return 'boxes'" in formatters
    assert "return 'siren'" in formatters
    assert "return 'trending-up'" in formatters
    assert "return 'hard-drive'" in formatters
    assert "return 'file-text'" in formatters
