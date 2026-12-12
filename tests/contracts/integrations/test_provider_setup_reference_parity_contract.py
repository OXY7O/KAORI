import re
from html import unescape
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parents[3] / 'app/templates'


@pytest.mark.parametrize(
    'provider_path',
    [
        'orchestration/container_orchestrator/providers/kubernetes/partials/_minimum_validation_rbac.html',
        'observability/metrics_source/partials/_minimum_validation_metrics.html',
        'registry/providers/harbor/partials/_minimum_validation_access.html',
        'source_control/github/partials/_minimum_validation_permissions.html',
        'storage/object_storage/providers/minio/partials/_minimum_validation_access.html',
        'secrets_management/vault/partials/_minimum_validation_policy.html',
    ],
)
def test_setup_reference_uses_shared_native_dialog_and_local_navigation(provider_path: str) -> None:
    source = (ROOT / 'integrations' / provider_path).read_text()
    assert 'integrations/components/_record_detail_modal.html' in source
    assert 'setup_reference.summary(' in source
    assert 'setup_reference.navigation(' in source
    assert 'setup_reference.example(' in source
    assert 'capability_detail.verification_panel(' not in source
    assert 'navigation_html=' in source
    assert 'x-teleport' not in source
    assert 'components/workspace_tabs.html' not in source
    assert 'role="tabpanel"' in source

    env = Environment(loader=FileSystemLoader(ROOT), autoescape=select_autoescape(('html',)))
    rendered = env.get_template(f'integrations/{provider_path}').render()
    dialog_id = re.search(r'data-dialog-target="([^"]+)"', rendered)
    assert dialog_id is not None
    assert f'<dialog id="{dialog_id.group(1)}"' in rendered
    assert rendered.count('<dialog ') == 1
    assert 'data-kaori-tab-variant="integrated-workspace"' in rendered
    assert ':aria-selected=' in rendered
    tab_controls = re.findall(r'<button\b[^>]*\brole="tab"[^>]*>', rendered)
    assert len(tab_controls) in (2, 3)
    for tab in tab_controls:
        assert 'rounded-none' in tab
        assert 'rounded-t-lg' not in tab
        assert 'bg-kaori-soft' not in tab
        assert 'border-kaori-primary' in tab
        assert 'focus-visible:ring-outline-focus' in tab
        assert '@keydown.arrow-right.prevent' in tab
        assert '@keydown.home.prevent' in tab
    controls = re.findall(r'aria-controls="([^"]+)"', rendered)
    assert len(controls) in (2, 3)
    assert len(set(controls)) == len(controls)
    for panel in controls:
        assert f'id="{panel}"' in rendered
    assert rendered.count('data-kaori-provider-setup-example') == len(controls)
    examples = re.findall(r'<code x-ref="example">(.*?)</code>', rendered, re.DOTALL)
    assert len(examples) == len(controls)
    assert all(unescape(example).strip() for example in examples)
    # Literal YAML/JSON/checklist examples retain their exact copy content after rendering.
    literals = re.findall(r'{% set example_value -%}(.*?){%- endset %}', source, re.DOTALL)
    if literals:
        assert [unescape(example).strip() for example in examples] == [
            unescape(literal).strip() for literal in literals
        ]


def test_setup_reference_navigation_reuses_registered_workspace_tabs() -> None:
    source = (ROOT / 'integrations/components/_provider_setup_reference.html').read_text()
    assert 'components/workspace_tabs.html' in source
    assert 'workspace_tabs.render(' in source
    assert 'modal=true' in source
    assert 'segmented_tabs.render(' not in source


def test_setup_example_owns_copy_and_bounded_code_viewport() -> None:
    source = (ROOT / 'integrations/components/_provider_setup_reference.html').read_text()
    assert 'data-kaori-provider-setup-example' in source
    assert 'navigator.clipboard.writeText($refs.example.textContent.trim())' in source
    assert 'Copy unavailable' in source
    assert 'max-h-[24rem] overflow-auto bg-kaori-primary-dark' in source


def test_ansible_has_no_redundant_setup_reference() -> None:
    provider = ROOT / 'integrations/orchestration/configuration_automation/providers/ansible'
    assert not (provider / '_minimum_validation_setup.html').exists()
    source = (provider / '_detail_configuration.html').read_text()
    assert 'setup_reference_template=' not in source
    assert 'compact_evidence_labels=' not in source
    assert 'monospace_evidence_labels=' in source


def test_default_workspace_tab_geometry_is_unchanged() -> None:
    env = Environment(loader=FileSystemLoader(ROOT), autoescape=select_autoescape(('html',)))
    tabs = env.get_template('components/workspace_tabs.html').module
    rendered = tabs.render([('baseline', 'Baseline', 'shield-check')])
    assert 'rounded-t-lg' in rendered
    assert 'bg-kaori-soft' in rendered
    assert 'rounded-none' not in rendered
