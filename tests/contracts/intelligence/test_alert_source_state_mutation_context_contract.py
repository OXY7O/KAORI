import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_source_unknown_scope_persists_across_modal_actions() -> None:
    template = (ROOT / 'app/templates/intelligence/partials/_alert_ops_case_workspace.html').read_text(encoding='utf-8')
    assert re.search(
        r'<input\s+type="hidden"\s+name="source_state"\s+'
        r'value="{{ payload\.filters\.source_state }}"',
        template,
    )
    assert 'name="severity" value="{{ payload.filters.severity }}"' in template
    assert 'name="domain" value="{{ payload.domain }}"' in template


def test_source_unknown_filter_preserves_registry_scope_and_htmx_target() -> None:
    template = (ROOT / 'app/templates/intelligence/partials/_alert_ops_active.html').read_text(encoding='utf-8')
    form = template.split('id="alert-operations-filter-form"', 1)[1].split('</form>', 1)[0]
    assert 'hx-target="#alert-operations-active-registry"' in form
    assert 'hx-trigger="change, input changed delay:350ms"' in form
    assert 'name="domain" value="{{ payload.domain }}"' in form
    assert 'name="asset" value="{{ payload.selected_asset_key }}"' in form
    assert 'name="provider" value="{{ payload.selected_provider }}"' in form
    assert '<select name="source_state"' in form
    assert "('unknown','Source Unknown')" in form
    assert '{% if payload.filters.source_state == value %}selected{% endif %}' in form
    assert 'source_state=payload.filters.source_state' in template
    assert "severity='unknown')" not in template
