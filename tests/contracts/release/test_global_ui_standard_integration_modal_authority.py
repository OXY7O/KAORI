from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

_SHARED_INTEGRATION_MODAL_AUTHORITIES = (
    'app/templates/integrations/components/_asset_owner_delete_modal.html',
    'app/templates/integrations/components/_observability_binding_modal.html',
)


def test_shared_integration_modals_own_intentional_semantic_borders() -> None:
    verifier = (ROOT / 'scripts/verify_ui_style.py').read_text(encoding='utf-8')
    baseline = json.loads((ROOT / 'docs/architecture/ui-style-debt-baseline.json').read_text(encoding='utf-8'))['files']

    for relative in _SHARED_INTEGRATION_MODAL_AUTHORITIES:
        source = (ROOT / relative).read_text(encoding='utf-8')

        assert f"'{relative}'" in verifier
        assert baseline.get(relative, {}).get('semantic_border_utilities', 0) == 0
        if relative.endswith('_asset_owner_delete_modal.html'):
            assert 'border-status-critical-border' not in source
            assert 'rounded-lg border border-outline-default bg-surface-subtle p-3' in source
            assert 'This action cannot be undone.' in source
            assert 'text-status-critical-text' in source
            assert 'bg-status-critical px-4' in source
            assert 'method="post"' in source
            assert 'name="csrf_token"' in source
        else:
            assert 'border-status-critical-border bg-status-critical-soft' in source
            assert '{{ binding_error }}' in source
