from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SHARED = ROOT / 'app/integrations/capability_registry.py'
PROM = ROOT / 'app/templates/integrations/observability/metrics_source/partials/_capability_registry.html'
ALERT = (
    ROOT
    / 'app/templates/integrations/observability/alert_source/providers/alertmanager/partials/_capability_registry.html'
)


def test_provider_capability_registries_share_server_side_filtering_contract():
    helper = SHARED.read_text()
    assert 'build_capability_registry_view' in helper
    assert 'paginate_sequence' in helper
    assert 'PER_PAGE_OPTIONS' in helper
    for template in (PROM, ALERT):
        text = template.read_text()
        assert 'data-kaori-server-filtered-registry' in text
        assert 'components/loading_bar.html' in text
        assert 'hx-target="#{{ target_id }}"' in text
        assert 'hx-swap="outerHTML"' in text
        assert 'hx-indicator="#{{ loading_id }}"' in text
        assert 'data-kaori-auto-submit' in text
        assert 'x-model' not in text
        assert 'setTimeout' not in text


def test_all_provider_capability_registry_headers_lead_with_canonical_clear_filters() -> None:
    """Preserve the shared clear-first DOM order across provider adapters."""
    registry_paths = (
        'app/templates/integrations/storage/object_storage/providers/minio/partials/_capability_registry.html',
        'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/partials/_capability_registry.html',
        'app/templates/integrations/registry/providers/harbor/partials/_capability_registry.html',
        'app/templates/integrations/observability/metrics_source/partials/_capability_registry.html',
        'app/templates/integrations/observability/alert_source/providers/alertmanager/partials/_capability_registry.html',
    )
    shared = (ROOT / 'app/templates/components/table_registry.html').read_text(encoding='utf-8')
    assert 'macro clear_filters_action(' in shared
    assert 'data-kaori-clear-filters' in shared

    for path in registry_paths:
        source = (ROOT / path).read_text(encoding='utf-8')
        header = source.split('<header', 1)[1].split('</header>', 1)[0]

        assert 'components/table_registry.html' in source, path
        assert header.count('registry_ui.clear_filters_action(') == 1, path
        assert header.count('table_label.metadata_label(') == 1, path
        assert (
            header.index('{% if filters.query')
            < header.index('registry_ui.clear_filters_action(')
            < header.index('{% endif %}', header.index('registry_ui.clear_filters_action('))
            < header.index('table_label.metadata_label(')
        ), path
        assert 'table_ui.action_classes()' in header, path
        assert "swap='outerHTML'" in header, path
        assert 'marker=' in header, path
        assert 'hx-get=' in source, path
        assert 'hx-target=' in source, path
        assert 'hx-indicator=' in source, path


def test_provider_capability_registry_guides_are_title_adjacent_and_unique() -> None:
    registry_root = ROOT / 'app/templates/integrations'
    paths = (
        'observability/alert_source/providers/alertmanager/partials/_capability_registry.html',
        'observability/metrics_source/partials/_capability_registry.html',
        'orchestration/container_orchestrator/providers/kubernetes/partials/_capability_registry.html',
        'registry/providers/harbor/partials/_capability_registry.html',
        'secrets_management/vault/partials/_capability_registry.html',
        'source_control/github/partials/_capability_registry.html',
        'storage/object_storage/providers/minio/partials/_capability_registry.html',
    )
    for path in paths:
        source = (registry_root / path).read_text(encoding='utf-8')
        header = source.split('<header', 1)[1].split('</header>', 1)[0]
        assert 'components/info_tip.html' in source, path
        assert header.count('info_tip.render(') == 1, path
        assert header.index('Capability Registry</h3>') < header.index('info_tip.render('), path
        assert header.index('info_tip.render(') < header.index('registry_ui.clear_filters_action('), path
        assert "placement='right', variant='guide'" in header, path

    openbao = (registry_root / 'secrets_management/openbao/detail.html').read_text(encoding='utf-8')
    header = openbao.split('<header', 1)[1].split('</header>', 1)[0]
    assert header.count('info_tip.render(') == 1
    assert header.index('Connection and Readiness</h2>') < header.index('info_tip.render(')
    assert "placement='right', variant='guide'" in header


def test_equivalent_provider_validation_actions_share_button_contract() -> None:
    root = ROOT / 'app/templates/integrations'
    paths = (
        'orchestration/container_orchestrator/providers/kubernetes/partials/_capability_workspace.html',
        'observability/alert_source/providers/alertmanager/partials/_detail_validation_content.html',
        'observability/metrics_source/partials/_detail_validation_content.html',
        'registry/providers/harbor/partials/_detail_validation.html',
        'secrets_management/vault/partials/_detail_validation.html',
        'storage/object_storage/providers/minio/partials/_detail_validation.html',
        'source_control/github/partials/_detail_validation.html',
        'secrets_management/openbao/detail.html',
        'orchestration/configuration_automation/providers/ansible/_detail_validation.html',
    )
    for path in paths:
        source = (root / path).read_text(encoding='utf-8')
        assert source.count('action_button.validation_submit(') == 1, path
    button = (ROOT / 'app/templates/components/action_button.html').read_text(encoding='utf-8')
    assert "'Run Full Validation', 'Validation Running'" in button
    assert 'disabled:cursor-wait disabled:opacity-70' in button
    ansible = (root / paths[-1]).read_text(encoding='utf-8')
    assert 'connection_validation_header.render(' in ansible
    assert 'provider_job_status.render_request(' in ansible
    assert 'data-kaori-request-status="ansible-validation-request-status"' in ansible


def test_shared_validation_button_preserves_worker_and_disabled_states() -> None:
    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    button = env.get_template('components/action_button.html').module
    idle = button.validation_submit()
    running = button.validation_submit(active=True)
    disabled = button.validation_submit(disabled=True)
    assert 'Run Full Validation' in idle
    assert 'disabled:opacity-70' in idle
    assert 'aria-busy="true"' not in idle
    assert 'aria-busy="true"' in running
    assert 'Validation Running' in running
    assert 'disabled:opacity-70' in running
    assert 'aria-busy="true"' not in disabled
    assert 'disabled:cursor-not-allowed' in disabled
