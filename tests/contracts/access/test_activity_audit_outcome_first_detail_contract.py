from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parents[3]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_warning_or_error_outcome_precedes_secondary_activity_and_metadata() -> None:
    detail = read('app/templates/access/activity_audit/partials/_activity_detail.html')
    assert '{% if item.failure_summary %}' in detail
    assert 'data-activity-outcome="recorded"' in detail
    assert 'aria-labelledby="activity-outcome-heading"' in detail
    assert "item.status == 'error'" in detail
    assert detail.index('data-activity-outcome="recorded"') < detail.index('Activity Detail')
    assert detail.index('data-activity-outcome="recorded"') < detail.index('Execution Evidence')
    assert detail.index('data-activity-outcome="recorded"') < detail.index('Trace References')
    assert detail.index('data-activity-outcome="recorded"') < detail.index('data-activity-audit-context')
    assert "item.failure_type != 'Operational Failure'" in detail
    assert 'Recorded Outcome' in detail
    assert 'item.message != item.failure_summary' in detail
    assert '{% if item.detail and item.detail != item.message and item.detail != item.failure_summary %}' in detail


def test_absent_or_present_failure_context_does_not_invent_blockers() -> None:
    detail = read('app/templates/access/activity_audit/partials/_activity_detail.html')
    assert '{% if item.failure_context %}' in detail
    assert 'data-activity-recorded-context-row' in detail
    assert '{% for evidence in item.failure_context %}' in detail
    assert 'detail_ui.stacked_detail_row(evidence.label, evidence.value)' in detail
    assert 'detail_ui.evidence_grid(item.failure_context' not in detail
    assert 'No separate failure-context fields are available in this Activity Register entry.' in detail
    assert 'Next Review Step' in detail
    assert 'Recorded Impact' in detail
    assert 'This guidance does not confirm a root cause or authorize mutation.' not in detail
    assert 'before deciding whether to retry' in detail
    assert '4 blocker(s)' not in detail
    assert 'No provider resource was modified.' not in detail
    assert 'Review the related configuration, target availability, and trace references before retrying.' not in detail


def test_audit_identity_and_source_evidence_remain_present() -> None:
    detail = read('app/templates/access/activity_audit/partials/_activity_detail.html')
    assert "('Evidence', 'Activity Register', 'Notification-backed')" in detail
    assert 'item.created_at|user_datetime' in detail
    assert 'Actor & Access' in detail
    assert 'Target Context' in detail
    assert 'activity-actor-context-heading' in detail
    assert 'activity-target-context-heading' in detail
    assert "{{ item.user_email or 'Not recorded' }}" in detail
    assert '{{ item.user_role }}' in detail
    assert '{{ item.user_auth_source }}' in detail
    assert '{{ item.target_type }}' in detail
    assert '{{ item.module_label }}' in detail
    assert 'data-activity-related-sources="committed-only"' in detail
    assert 'No duplicate event is created.' in detail
    assert 'item.trace_references' in detail
    assert 'item.changed_fields' in detail
    assert 'item.execution_evidence' in detail
    assert 'item.technical_evidence' in detail
    assert 'detail_ui.stacked_detail_row(evidence.label, evidence.value)' in detail


def test_optional_evidence_uses_shared_accessible_disclosure_not_custom_js() -> None:
    detail = read('app/templates/access/activity_audit/partials/_activity_detail.html')
    assert '{% import "components/view_more_content.html" as view_more %}' in detail
    assert "'Additional Evidence'" in detail
    assert "aria_label='Additional Evidence'" in detail
    assert "'Technical Evidence'" in detail
    assert 'open_by_default=false' in detail
    assert 'View Additional Evidence' in detail
    assert 'View Technical Evidence' in detail
    for prohibited in ('onclick=', 'hx-post=', '<form', 'style='):
        assert prohibited not in detail


def test_warning_detail_uses_attention_not_an_implied_failure_or_retry() -> None:
    detail = read('app/templates/access/activity_audit/partials/_activity_detail.html')
    assert "'Failure Summary' if item.status == 'error' else 'Attention Summary'" in detail
    assert "'Next Review Step' if item.status == 'error' else 'Review Guidance'" in detail
    assert "item.status == 'error' and item.failure_summary else item.message" in detail
    assert "{% elif item.status == 'error' %}" in detail
    assert 'Normalized outcome and available evidence.' in detail
    assert 'Normalized Recorded Outcome' in detail
    assert "'Recorded Failure Context' if item.status == 'error' else 'Recorded Context'" in detail
    assert 'Review recorded changes and trace references if further verification is needed.' in detail
    assert 'before deciding whether to retry.' in detail


def test_warning_preserves_recorded_evidence_and_error_review_guidance() -> None:
    detail = read('app/templates/access/activity_audit/partials/_activity_detail.html')
    assert '{% if item.failure_summary %}' in detail
    assert "item.status == 'error'" in detail
    assert 'item.changed_fields' in detail
    assert 'item.trace_references' in detail
    assert 'item.failure_context' in detail
    assert 'item.related_sources' in detail
    assert 'No separate failure-context fields are available in this Activity Register entry.' in detail
    assert 'data-activity-outcome="recorded"' in detail


@pytest.mark.parametrize('status', ['success', 'info', 'warning', 'error'])
@pytest.mark.parametrize('context_count', [0, 1, 3])
def test_rendered_activity_detail_preserves_outcome_and_context_by_event_status(
    status: str, context_count: int
) -> None:
    environment = Environment(
        loader=FileSystemLoader(ROOT / 'app/templates'),
        autoescape=True,
    )
    environment.filters['user_datetime'] = str
    template = environment.get_template('access/activity_audit/partials/_activity_detail.html')
    attention = status in {'warning', 'error'}
    context = [
        {'label': f'Reason {index}', 'value': f'<raw_{index}>', 'supporting': f'Support {index}'}
        for index in range(context_count)
    ]
    html = template.render(
        item={
            'title': 'Example activity',
            'status': status,
            'status_label': status.title(),
            'event_icon': 'shield-check',
            'category_label': 'Access',
            'category_icon': 'shield-check',
            'message': 'Recorded impact',
            'failure_summary': 'Long <outcome>\nSecond line' if attention else None,
            'failure_type': 'Idle Timeout' if attention else None,
            'failure_context': context if attention else [],
            'user_label': 'KAORI System',
            'user_role': 'System Runtime',
            'target_name': 'Production <target> ' + 'x' * 180,
            'target_type': 'Security Control',
            'created_at': '2026-12-01',
            'created_label': 'Recorded',
            'module_label': 'Access',
            'user_auth_source': 'System',
            'trace_references': [{'label': 'Source', 'value': 'Authentication security'}],
        }
    )
    assert 'data-resource-detail-header' in html
    assert 'data-kaori-summary-layout="balanced"' in html
    assert html.count('line-clamp-1') == 1
    full_target = html.split('data-activity-full-target-name', 1)[1].split('</dd>', 1)[0]
    assert 'Production &lt;target&gt; ' + 'x' * 180 in full_target
    assert 'line-clamp' not in full_target
    assert '<target>' not in html
    assert 'data-activity-audit-context' in html
    assert 'Trace References' in html
    assert ('data-activity-outcome="recorded"' in html) is attention
    assert html.count('data-activity-recorded-context-row') == (context_count if attention else 0)
    assert ('Failure Summary' in html) is (status == 'error')
    assert ('Attention Summary' in html) is (status == 'warning')
    assert ('No separate failure-context fields are available' in html) is (status == 'error' and not context)
    if attention:
        assert 'Long &lt;outcome&gt;\nSecond line' in html
        assert 'Recorded Impact' in html
        assert ('Next Review Step' in html) is (status == 'error')
        assert ('Review Guidance' in html) is (status == 'warning')
        for index in range(context_count):
            assert f'&lt;raw_{index}&gt;' in html
            assert f'Support {index}' in html
            assert f'<raw_{index}>' not in html


@pytest.mark.parametrize(
    ('layout', 'preview_index', 'expected_preview'),
    [
        ('default', 1, False),
        ('unified', 1, False),
        ('target-wide', 1, False),
        ('balanced', None, False),
        ('balanced', 1, True),
    ],
)
def test_summary_preview_is_opt_in_and_preserves_legacy_variants(
    layout: str, preview_index: int | None, expected_preview: bool
) -> None:
    environment = Environment(
        loader=FileSystemLoader(ROOT / 'app/templates'),
        autoescape=True,
    )
    macro = environment.get_template('components/details/_detail_content.html').module.summary_strip
    metrics = [
        ('Actor', 'KAORI System', 'System Runtime'),
        ('Target', 'Long <target> ' + 'x' * 180, 'Security Control'),
        ('Recorded', '2026-12-01', 'Recorded'),
        ('Evidence', 'Activity Register', 'Notification-backed'),
    ]
    html = macro(metrics, layout=layout, pinned=False, preview_index=preview_index)
    assert ('line-clamp-1' in html) is expected_preview
    assert ('xl:col-span-2' in html) is (layout == 'target-wide')
    assert ('lg:col-span-2' in html) is (layout == 'unified')
    assert 'Long &lt;target&gt; ' + 'x' * 180 in html
    assert '<target>' not in html
