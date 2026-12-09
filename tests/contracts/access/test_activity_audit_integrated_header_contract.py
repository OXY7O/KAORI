from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding='utf-8')


def test_context_strip_is_first_scroll_body_band_outside_close_button_lane() -> None:
    detail = read('app/templates/access/activity_audit/partials/_activity_detail.html')
    shared = read('app/templates/components/details/_detail_content.html')
    host_js = read('app/static/js/detail_rows.js')

    header_start = detail.index('<header data-resource-detail-header')
    header_close = detail.index('</header>', header_start)
    summary = detail.index('detail_ui.summary_strip([', header_start)
    body_start = detail.index('<div class="space-y-4 p-5">', header_close)
    assert header_start < header_close < body_start < summary
    assert summary < detail.index('{% if item.failure_summary %}', body_start)
    assert 'data-activity-full-target-name' in detail
    assert detail.count('detail_ui.summary_strip([') == 1
    assert "layout='balanced', pinned=false, preview_index=1" in detail
    assert "('Actor', item.user_label, item.user_role)" in detail
    assert "('Target', item.target_name, item.target_type)" in detail
    assert "('Recorded', item.created_at|user_datetime, item.created_label)" in detail
    assert "('Evidence', 'Activity Register', 'Notification-backed')" in detail
    assert 'grid min-w-0 gap-px overflow-hidden rounded-lg border border-outline-subtle' in shared
    assert 'gap-y-4 rounded-xl border border-outline-subtle bg-surface-card' not in shared
    assert 'data-kaori-summary-layout="balanced"' in shared
    assert 'data-kaori-summary-layout="target-wide"' in shared
    assert 'sm:grid-cols-2 xl:grid-cols-4' in shared
    assert "shell.querySelector(':scope > [data-resource-detail-header]')" in host_js
    assert 'header.remove()' in host_js
    assert 'elements.header.replaceChildren(...cloneChildren(header))' in host_js
    assert "'xl:col-span-2' if target_wide and loop.index0 == 1" in shared


def test_audit_context_avoids_narrow_three_way_role_and_email_columns() -> None:
    detail = read('app/templates/access/activity_audit/partials/_activity_detail.html')
    context = detail.split('<section data-activity-audit-context', 1)[1].split('{% if item.additional_evidence %}', 1)[
        0
    ]
    assert 'grid min-w-0 gap-px bg-outline-subtle sm:grid-cols-2' in context
    assert context.count('<dl class="divide-y divide-outline-subtle">') == 2
    assert context.count('<dt class="text-xs font-medium text-content-muted">') == 6
    assert 'activity-actor-context-heading' in context
    assert 'activity-target-context-heading' in context
    assert 'sm:grid-cols-3' not in context
    for value in (
        "{{ item.user_email or 'Not recorded' }}",
        '{{ item.user_role }}',
        '{{ item.user_auth_source }}',
        '{{ item.target_name }}',
        '{{ item.target_type }}',
        '{{ item.module_label }}',
    ):
        assert value in context
    assert '[overflow-wrap:anywhere]' in context


def test_read_only_committed_evidence_and_disclosure_unchanged() -> None:
    detail = read('app/templates/access/activity_audit/partials/_activity_detail.html')
    assert 'data-activity-outcome="recorded"' in detail
    assert 'data-activity-related-sources="committed-only"' in detail
    assert 'item.trace_references' in detail
    assert 'item.changed_fields' in detail
    assert 'item.execution_evidence' in detail
    assert 'item.technical_evidence' in detail
    assert 'data-activity-metadata-layout="responsive-pairs"' in detail
    for forbidden in ('onclick=', 'hx-post=', 'style=', '<form'):
        assert forbidden not in detail
