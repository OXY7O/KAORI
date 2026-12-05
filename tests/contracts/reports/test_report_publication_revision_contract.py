"""Report revision paths retain canonical artifact and lifecycle boundaries."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding='utf-8')


def test_generation_routes_and_workers_refuse_in_place_replacement():
    route = read('app/reports/export/routes.py')
    enqueue = read('app/reports/jobs/service.py')
    worker = read('app/reports/export/service.py')
    assert route.index('report = prepare_publication_revision(') < route.index('dispatch = enqueue_report_generation(')
    assert 'report_id = report.id' in route
    assert 'Published reports require a new publication revision.' in enqueue
    assert worker.index('if report.file_path:') < worker.index('artifact_format.renderer(report, staging_path)')


def test_revision_history_uses_existing_detail_and_no_new_reader():
    template = read('app/templates/reports/generated/detail.html')
    history = template.split('data-report-publication-revisions>', 1)[1]
    assert "history['items']" in history
    assert "url_for('reports.generated_report_detail', report_id=item.id" in history
    assert 'download_report_artifact' not in history
    assert 'revision_page=' in history
    assert 'Latest Request' in history
    assert 'components/pagination.html' in template
    assert 'pagination_ui.footer_classes()' in history
    assert 'pagination_ui.navigation_classes(false)' in history
    assert 'pagination_ui.navigation_classes(true)' in history
    assert 'pagination_ui.numeric_pages(' in history
    assert "page_param='revision_page'" in history
    assert "path_params={'report_id': payload.report.id}" in history
    assert "query_params={'next': payload.registry_return_url}" in history
    assert 'aria-disabled="true"' in history
    assert 'Showing {{ history.pagination.start_item }}' in history
    assert 'allowed_per_page=(5,)' in read('app/reports/revisions.py')


def test_series_cleanup_is_held_until_revision_lifecycle_qualification():
    source = read('app/platform_operations/data_lifecycle/retention/domains/generated_report.py')
    eligible = source.split('def _eligible_filter(', 1)[1].split('def _safety_hold_filter(', 1)[0]
    hold = source.split('def _safety_hold_filter(', 1)[1].split('def _status_age_filter(', 1)[0]
    assert 'Report.revision_series.is_(None)' in eligible
    assert 'Report.revision_series.is_not(None)' in hold
    migration = read('migrations/versions/20261203_report_revisions.py')
    assert "down_revision = '20261202_report_retained_reader'" in migration
    assert 'requires explicit preservation before downgrade' in migration
