from pathlib import Path

import pytest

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
        'orchestration/configuration_automation/providers/ansible/_minimum_validation_setup.html',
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


def test_setup_reference_navigation_reuses_registered_segmented_tabs() -> None:
    source = (ROOT / 'integrations/components/_provider_setup_reference.html').read_text()
    assert 'components/segmented_tabs.html' in source
    assert 'segmented_tabs.render(' in source
    assert 'fill=true, alpine=true' in source


def test_setup_example_owns_copy_and_bounded_code_viewport() -> None:
    source = (ROOT / 'integrations/components/_provider_setup_reference.html').read_text()
    assert 'data-kaori-provider-setup-example' in source
    assert 'navigator.clipboard.writeText($refs.example.textContent.trim())' in source
    assert 'Copy unavailable' in source
    assert 'max-h-[24rem] overflow-auto bg-kaori-primary-dark' in source
