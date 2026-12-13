from pathlib import Path

from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parents[3]


def read(path: str) -> str:
    return (ROOT / path).read_text()


PROVIDER_TEMPLATE_ROOTS = {
    'metrics': 'app/templates/integrations/observability/metrics_source',
    'alertmanager': 'app/templates/integrations/observability/alert_source/providers/alertmanager',
    'minio': 'app/templates/integrations/storage/object_storage/providers/minio',
}


def test_domain_workspace_separates_tabs_from_registry_surface_and_preserves_readability() -> None:
    template = read('app/templates/integrations/partials/_domain_workspace.html')
    assert 'data-kaori-domain-registry-surface' in template
    assert 'overflow-hidden rounded-xl border border-outline-subtle' in template
    assert 'overflow-x-auto' in template
    assert 'min-w-[920px]' in template
    assert '[overflow-wrap:anywhere]' in template
    assert 'table-fixed' not in template


def test_operator_facing_metrics_sources_use_provider_neutral_contract() -> None:
    module = read('app/integrations/observability/metrics_source/__init__.py')
    service = read('app/integrations/service.py')
    detail = read('app/templates/integrations/observability/metrics_source/partials/_detail_configuration.html')
    form = read('app/templates/integrations/observability/metrics_source/instance_form.html')
    assert "runtime_label='Metrics Sources'" in module
    assert "'provider_key': provider.key" in service
    assert "'provider_label': provider.label" in service
    assert "'provider_key': provider.key" in service
    assert '{% set metrics_source_label = provider.label %}' in detail
    assert '{% set metrics_source_label = provider.label %}' in form
    assert 'Metrics Source Contract' in form


def test_loading_bars_are_operation_scoped() -> None:
    for provider in ('metrics', 'alertmanager', 'minio'):
        registry = read(f'{PROVIDER_TEMPLATE_ROOTS[provider]}/partials/_capability_registry.html')
        assert 'active=validation_job and validation_job.is_active' not in registry
        assert 'hx-indicator="#{{ loading_id }}"' in registry or provider == 'minio'

        validation_name = '_detail_validation_content.html' if provider != 'minio' else '_detail_validation.html'
        validation = read(f'{PROVIDER_TEMPLATE_ROOTS[provider]}/partials/{validation_name}')
        loading_key = 'metrics-source' if provider == 'metrics' else provider
        assert f'{loading_key}-validation-loading' in validation
        assert f'hx-indicator="#{loading_key}-validation-loading"' in validation


def test_validation_and_runtime_refresh_tab_badges_oob() -> None:
    tabs = read('app/templates/components/framed_workspace_tabs.html')
    assert 'macro badge_oob' in tabs
    assert 'hx-swap-oob="innerHTML"' in tabs
    assert 'class="hidden"' in tabs
    assert 'hx-swap-oob="outerHTML"' not in tabs.split('macro badge_oob', 1)[1]

    for provider in ('metrics', 'alertmanager', 'minio'):
        validation_name = '_detail_validation_content.html' if provider != 'minio' else '_detail_validation.html'
        runtime_name = '_runtime_panel.html' if provider != 'minio' else '_detail_runtime.html'
        validation = read(f'{PROVIDER_TEMPLATE_ROOTS[provider]}/partials/{validation_name}')
        runtime = read(f'{PROVIDER_TEMPLATE_ROOTS[provider]}/partials/{runtime_name}')

        badge_key = 'metrics-source' if provider == 'metrics' else provider
        assert f'badge_oob("{badge_key}", "validation"' in validation
        assert f'badge_oob("{badge_key}", "runtime"' in runtime


def test_source_control_hero_copy_uses_compact_taxonomy_text() -> None:
    taxonomy = read('app/definitions/catalogs/integrations/taxonomy.yaml')
    domain = read('app/templates/integrations/domain.html')
    source_control = taxonomy.split('- key: source_control\n  label: Source Control\n', 1)[1]
    description = source_control.split('  description: ', 1)[1].split('\n', 1)[0]

    # Prefer a concise semantic description over clipping or nowrap at mobile widths.
    assert len(description) <= 60
    assert 'source control providers' in description.lower()
    assert 'governed' in description.lower()
    assert 'page_hero.description_classes()' in domain


def test_source_control_header_uses_one_canonical_provider_workspace_action() -> None:
    workspace = read('app/templates/integrations/partials/_domain_workspace.html')
    actions = read('app/templates/integrations/components/_provider_workspace_actions.html')
    # The reviewed Registry flow uses the provider type's existing workspace link.
    assert workspace.count('provider_workspaces.render(') == 1
    assert actions.count('data-kaori-provider-workspaces-trigger') == 1
    assert "url_for('integrations.choose_integration_provider', integration_type=item.key)" in actions
    assert 'GitHub · First Provider' not in workspace
    assert 'GitHub · Open Provider' not in workspace
    assert "domain.key == 'source_control'" in workspace
    assert 'workspace_tabs = [workspace_tabs[0]]' in workspace


def test_domain_registry_clear_filters_stays_on_header_right() -> None:
    workspace = read('app/templates/integrations/partials/_domain_workspace.html')
    clear_action = read('app/templates/components/table_registry.html')
    registry = workspace.split('data-kaori-domain-registry-surface', 1)[1]
    header = registry.split('{% call registry_ui.filter_form(', 1)[0]

    assert 'Provider Registry Filters' in header
    assert header.index('Provider Registry Filters') < header.index('registry_ui.clear_filters_link(')
    assert '{% if provider_filters_active %}' in header
    assert 'registry_ui.clear_filters_link(' in header
    assert 'lead=false' in header  # Avoid shared macro default order-first.
    assert 'table_ui.action_classes()' in header
    assert 'query_params=provider_clear_query' in header
    assert "page_param='provider_page'" in header
    assert "per_page_param='provider_per_page'" in header

    # Keep existing canonical GET/HTMX/reset, Rows and conditional visibility.
    assert 'clear_filters_action(clear_url,' in clear_action
    assert "sync='closest section:replace'" in clear_action
    assert 'lead=lead' in clear_action
    assert "'binding_per_page': binding_per_page" in workspace


def test_source_control_action_selects_provider_before_registration() -> None:
    """The shared workspace link must resolve to the provider, not its domain."""
    kernel = read('app/integrations/source_control/source_control/providers/github/kernel_contract.py')
    provider_routes = read('app/integrations/source_control/source_control/providers/github/application/routes.py')
    workspace = read('app/templates/integrations/partials/_domain_workspace.html')

    assert "workspace_endpoint='github_source.index'" in kernel
    assert "workspace_endpoint='integrations.source_control'" not in kernel
    assert "url_prefix='/integrations/source-control/github'" in provider_routes
    assert "@github_source_bp.route('/connections/new', methods=['GET', 'POST'])" in provider_routes
    actions = read('app/templates/integrations/components/_provider_workspace_actions.html')
    assert "url_for('integrations.choose_integration_provider', integration_type=item.key)" in actions
    assert 'Open Workspace' in actions
    assert "'Source Control Connections' if domain.key == 'source_control'" in workspace


def test_all_integration_domains_select_provider_before_registration() -> None:
    routes = read('app/integrations/routes.py')
    workspace = read('app/templates/integrations/partials/_domain_workspace.html')
    picker = read('app/templates/integrations/provider_selector.html')
    matrix = read('app/definitions/catalogs/integrations/provider_matrix.yaml')

    assert "@integrations_bp.get('/providers/<string:integration_type>')" in routes
    assert "@permission_required('integrations.manage')" in routes
    actions = read('app/templates/integrations/components/_provider_workspace_actions.html')
    assert 'provider_workspaces.render(domain, integration_types' in workspace
    assert "url_for('integrations.choose_integration_provider', integration_type=item.key)" in actions
    assert 'provider_kinds(integration_type)' in routes
    selection = ' '.join(routes.split())
    assert 'if kind.available and (kind.integration_type, kind.key) in _PROVIDER_REGISTRATION_ENDPOINTS' in selection
    assert "and (kind.key != 'openbao' or local_provider_enabled())" in selection

    for domain in ('orchestration', 'observability', 'storage', 'registry', 'secrets_management', 'source_control'):
        assert f'domain_key: {domain}' in matrix
    for target in (
        "'cluster.add_cluster'",
        "'alertmanager.new_instance'",
        "'minio.new_instance'",
        "'harbor.new_instance'",
        "'vault.new_instance'",
        "'github_source.new_connection'",
    ):
        assert target in routes

    assert "redirect(url_for('integrations.select_metrics_source_provider'))" in routes
    assert 'data-kaori-provider-selector' in picker
    assert 'if provider.registration_url' in picker
    assert 'Register {{ provider.label }}' in picker
    assert 'components/info_tip.html' in picker
    assert 'url_for(domain.workspace_endpoint)' in picker


def test_provider_overviews_share_provider_first_registration_contract() -> None:
    provider_landing_pages = {
        'object_storage': 'app/templates/integrations/storage/object_storage/providers/minio/index.html',
        'registry': 'app/templates/integrations/registry/providers/harbor/index.html',
        'secrets_pki': 'app/templates/integrations/secrets_management/vault/index.html',
        'container_orchestrator': (
            'app/templates/integrations/orchestration/container_orchestrator/providers/kubernetes/frontpage.html'
        ),
        'alert_source': 'app/templates/integrations/observability/alert_source/providers/alertmanager/frontpage.html',
        'source_control': 'app/templates/integrations/source_control/github/index.html',
    }
    for integration_type, path in provider_landing_pages.items():
        assert 'integrations.choose_integration_provider' in read(path), integration_type
        assert f'integration_type="{integration_type}"' in read(path) or (
            f"integration_type='{integration_type}'" in read(path)
        )

    metrics_landing = read('app/templates/integrations/observability/metrics_source/frontpage.html')
    assert 'integrations.select_metrics_source_provider' in metrics_landing


def test_metrics_provider_selector_inherits_approved_shared_chooser() -> None:
    selector = read('app/templates/integrations/observability/metrics_source/provider_selector.html')
    shared = read('app/templates/integrations/provider_selector.html')
    routes = read('app/integrations/routes.py')
    tooltip = read('app/templates/components/info_tip.html')

    # Metrics owns its provider-specific data, but never a duplicate card/hero template.
    assert '{% extends "integrations/provider_selector.html" %}' in selector
    assert '{% block title %}Choose Metrics Source Provider · KAORI{% endblock title %}' in selector
    assert '<article' not in selector
    assert 'info_tip.render(' not in selector

    # All six domains share the approved KAORI card, Guide, and registration actions.
    assert 'Adapters own validation and runtime.' in shared
    assert 'data-kaori-provider-card-grid' in shared
    assert 'integration_ui.palette_icon("layers-3", "brand", size="lg")' in shared
    assert 'provider.icon|default(domain.icon)' in shared
    assert 'provider.description is defined and provider.description' in shared
    assert 'provider.secondary_label|default("Protocol")' in shared
    assert 'info_tip.render("provider-choices-" ~ integration_type' in shared
    assert 'variant="guide"' in shared
    assert 'data-kaori-provider-disabled' in shared
    assert 'href="{{ provider.registration_url }}"' in shared
    assert 'Register {{ provider.label }}' in shared
    assert 'info_tip.render("metrics-adapter-' not in selector
    assert 'info_tip.render("metrics-query-' not in selector
    assert 'data-kaori-info-tip-trigger' in tooltip

    # Provider-owned Prometheus/Thanos forms and meaningful query-language metadata persist.
    assert "admitted_kinds = {kind.key: kind for kind in provider_kinds('metrics_source')}" in routes
    assert "url_for('integrations.register_metrics_source', provider_key=provider.key)" in routes
    assert "'secondary_label': 'Query Language'" in routes
    assert "'protocol': provider.query_language.upper()" in routes
    assert "'lifecycle': admitted_kinds[provider.key].lifecycle" in routes
    assert 'if admitted_kinds[provider.key].available' in routes
    assert "domain=get_domain_definition('observability')" in routes
    assert "integration_type='metrics_source'" in routes
    assert "guide_title='Metrics Provider Selection'" in routes


def test_shared_provider_selection_visual_contract_covers_all_six_domains() -> None:
    from app.integrations.provider_matrix import provider_kinds
    from app.integrations.taxonomy import ordered_domain_definitions

    domains = {domain.key for domain in ordered_domain_definitions()}
    assert domains == {
        'orchestration',
        'observability',
        'storage',
        'registry',
        'secrets_management',
        'source_control',
    }
    types = {
        'container_orchestrator': 'orchestration',
        'metrics_source': 'observability',
        'alert_source': 'observability',
        'object_storage': 'storage',
        'registry': 'registry',
        'secrets_pki': 'secrets_management',
        'source_control': 'source_control',
    }
    for integration_type, domain_key in types.items():
        kinds = provider_kinds(integration_type)
        assert kinds
        assert all(kind.domain_key == domain_key for kind in kinds)

    shared = read('app/templates/integrations/provider_selector.html')
    routes = read('app/integrations/routes.py')
    assert 'md:grid-cols-2 xl:grid-cols-3' in shared
    assert 'Registration is not yet available.' in shared
    assert shared.count('info_tip.render(') == 1
    assert '<dt class="text-xs font-semibold text-content-muted">Adapter</dt>' in shared
    assert 'if provider.registration_url' in shared
    assert 'data-kaori-provider-disabled' in shared
    assert "'integrations/provider_selector.html'" in routes
    assert "'integrations/observability/metrics_source/provider_selector.html'" in routes


def test_source_control_provider_matrix_declares_planned_inert_provider_choices() -> None:
    from app.integrations.provider_matrix import provider_kinds

    kinds = {provider.key: provider for provider in provider_kinds('source_control')}
    assert set(kinds) == {'github', 'gitlab', 'bitbucket'}
    assert kinds['github'].available is True
    assert kinds['github'].lifecycle == 'available'
    assert kinds['github'].adapter_key == 'github_rest_v3'

    for key in ('gitlab', 'bitbucket'):
        assert kinds[key].lifecycle == 'planned'
        assert kinds[key].available is False
        assert kinds[key].adapter_key == 'not_implemented'
        assert kinds[key].protocol == 'not_defined'


def test_source_control_provider_card_registration_is_provider_owned_and_disabled_when_planned() -> None:
    route = read('app/integrations/routes.py')
    selector = read('app/templates/integrations/provider_selector.html')

    assert 'kinds = sorted(provider_kinds(integration_type)' in route
    assert '(not kind.available, kind.label.casefold())' in route
    assert "'lifecycle': kind.lifecycle" in route
    assert "('source_control', 'github'): 'github_source.new_connection'" in route
    assert "('source_control', 'gitlab')" not in route
    assert "('source_control', 'bitbucket')" not in route
    assert 'data-kaori-provider-card-grid' in selector
    assert 'xl:grid-cols-3' in selector
    assert 'data-kaori-provider-lifecycle="{{ provider.lifecycle }}"' in selector
    assert "table_label.status_label('Planned', 'unknown')" in selector
    assert "table_label.status_label('Available', 'normal')" in selector
    assert 'if provider.registration_url' in selector
    assert 'href="{{ provider.registration_url }}"' in selector
    assert 'data-kaori-provider-register' in selector
    assert 'data-kaori-provider-disabled' in selector
    assert "action_button.classes('locked-info', full=true)" in selector
    assert 'disabled' in selector
    assert 'Register {{ provider.label }}' in selector
    assert 'Not implemented' in route
    assert 'Not defined' in route


def test_provider_cards_preserve_section_guide_without_field_question_icons() -> None:
    selector = read('app/templates/integrations/provider_selector.html')
    tooltip = read('app/templates/components/info_tip.html')
    controller = read('app/static/js/info_tips.js')

    # Contextual guidance belongs to the shared section header, not each field.
    assert selector.count('info_tip.render(') == 1
    assert 'info_tip.render("provider-choices-" ~ integration_type' in selector
    assert 'variant="guide"' in selector
    assert 'info_tip.render("adapter-" ~ integration_type' not in selector
    assert 'info_tip.render("protocol-" ~ integration_type' not in selector
    assert '<dt class="text-xs font-semibold text-content-muted">Adapter</dt>' in selector
    assert 'provider.secondary_label|default("Protocol")' in selector
    assert 'integration_ui.palette_icon("layers-3", "brand", size="lg")' in selector

    # Compact text fits desktop grid without forcing clipping on phones.
    assert 'Registration is not yet available.' in selector
    assert 'Provider support is planned. No registration or runtime is available.' not in selector
    assert 'whitespace-nowrap' not in selector
    assert 'truncate' not in selector

    # The remaining title-level Guide retains KAORI's established controller.
    assert 'data-kaori-info-tip-trigger' in tooltip
    assert 'data-kaori-info-tip-preview' in tooltip
    for interaction in ("'pointerover'", "'focusin'", "'click'", "'keydown'"):
        assert interaction in controller
    assert "event.key === 'Escape'" in controller
    assert 'portal.appendChild(preview)' in controller
    assert '<style' not in selector
    assert '<script' not in selector


def test_consumer_asset_identity_is_shared_and_omits_duplicate_taxonomy_label() -> None:
    from jinja2 import DictLoader, Environment

    shared_path = 'app/templates/integrations/components/_workspace.html'
    shared = read(shared_path)
    domain = read('app/templates/integrations/partials/_domain_workspace.html')
    domain_service = read('app/integrations/domain_service.py')
    domain_page = read('app/templates/integrations/domain.html')
    providers = (
        'app/templates/integrations/observability/metrics_source/partials/_binding_registry.html',
        'app/templates/integrations/observability/alert_source/providers/alertmanager/partials/_binding_registry.html',
    )

    assert (
        'macro consumer_asset_identity(label, asset_type, metadata=none, type_label=none, metadata_is_key=false)'
        in shared
    )
    assert "palette_icon(asset_icon, 'brand', size='sm')" in shared
    assert 'type_label|trim|lower != label|trim|lower' in shared
    assert 'show_type_inline = distinct_type and not metadata_is_key' in shared
    assert '<span class="sr-only">Asset type: {{ type_label }}</span>' in shared
    assert 'data-kaori-consumer-asset-identity' in shared
    assert 'integrations/partials/_domain_workspace.html' in domain_page
    assert "'asset_type': binding.asset_type" in domain_service
    assert 'integration_ui.consumer_asset_identity(row.consumer_label,' in domain
    assert 'row.asset_type,' in domain
    assert 'metadata=row.asset_key' in domain
    assert 'type_label=row.asset_type_label' in domain
    assert 'metadata_is_key=true' in domain
    assert '{{ row.asset_type_label }} · {{ row.asset_key }}' not in domain
    assert 'row.source_name' in domain
    assert 'binding_registry_pagination.allowed_per_page' in domain

    for path in providers:
        provider = read(path)
        assert 'integration_ui.consumer_asset_identity(row.scope_label,' in provider
        assert 'row.binding.asset_type' in provider
        assert 'metadata=row.consumer_profile_label' in provider
        assert 'type_label=row.scope_type_label' in provider
        assert 'data-kaori-binding-registry-table' in provider
        assert 'data-kaori-binding-view-more' in provider

    templates = {
        'integrations/components/_workspace.html': shared,
        'components/loading_bar.html': '',
    }
    env = Environment(loader=DictLoader(templates), autoescape=True)
    macro = env.get_template('integrations/components/_workspace.html').module.consumer_asset_identity

    kubernetes = str(macro('Kubernetes Cluster', 'kubernetes_cluster', 'cluster-123', 'Kubernetes Cluster', True))
    assert 'data-lucide="boxes"' in kubernetes
    assert 'title="Kubernetes Cluster">Kubernetes Cluster</p>' in kubernetes
    assert 'title="cluster-123"' in kubernetes
    assert '<span class="font-mono">cluster-123</span>' in kubernetes
    assert '<span class="text-content-secondary">Kubernetes Cluster</span>' not in kubernetes

    storage = str(macro('Object Storage System', 'object_storage_system', 'storage-456', 'Object Storage System', True))
    assert 'data-lucide="database"' in storage
    assert '<span class="font-mono">storage-456</span>' in storage
    assert '<span class="text-content-secondary">Object Storage System</span>' not in storage

    # Custom-named domain consumers keep the same compact title + key hierarchy
    # as Orchestration. The distinct taxonomy remains available to assistive tech.
    custom_name = str(macro('Kubernetes X300', 'kubernetes_cluster', 'cluster-789', 'Kubernetes Cluster', True))
    assert 'title="Kubernetes X300 · Kubernetes Cluster">Kubernetes X300</p>' in custom_name
    assert '<span class="sr-only">Asset type: Kubernetes Cluster</span>' in custom_name
    assert '<span class="text-content-secondary">Kubernetes Cluster</span>' not in custom_name
    assert '<span class="font-mono">cluster-789</span>' in custom_name

    minio = str(
        macro(
            'MinIO X300',
            'object_storage_system',
            '5a42bc37-4301-4dc1-85f5-f26a0d64aa06',
            'Object Storage System',
            True,
        )
    )
    assert 'data-lucide="database"' in minio
    assert 'title="MinIO X300 · Object Storage System">MinIO X300</p>' in minio
    assert '<span class="sr-only">Asset type: Object Storage System</span>' in minio
    assert '<span class="font-mono">5a42bc37-4301-4dc1-85f5-f26a0d64aa06</span>' in minio
    assert '<span class="text-content-secondary">Object Storage System</span>' not in minio
    assert 'Object Storage System · 5a42' not in minio

    provider_scope = str(macro('Kubernetes Cluster', 'kubernetes_cluster', 'Production Profile', 'Kubernetes Cluster'))
    assert 'Production Profile' in provider_scope
    assert '<span class="text-content-secondary">Kubernetes Cluster</span>' not in provider_scope
    assert '<span class="font-mono">' not in provider_scope

    # Provider-owned profile registries still display distinct taxonomy context.
    provider_custom = str(macro('MinIO X300', 'object_storage_system', 'Production Profile', 'Object Storage System'))
    assert '<span class="text-content-secondary">Object Storage System</span>' in provider_custom
    assert 'Production Profile' in provider_custom
    assert '<span class="sr-only">Asset type: Object Storage System</span>' not in provider_custom


def test_registry_consumer_asset_id_has_context_without_changing_other_domains() -> None:
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    component = env.get_template('integrations/components/_workspace.html').module

    registry_html = str(
        component.consumer_asset_identity(
            'Harbor X300',
            'registry_instance',
            metadata='6',
            type_label='Registry Instance',
            metadata_is_key=True,
        )
    )
    assert '>Harbor X300</p>' in registry_html
    assert '>Asset ID:</span>' in registry_html
    assert '<span class="font-mono">6</span>' in registry_html
    assert 'data-lucide="package"' in registry_html
    assert 'Asset type: Registry Instance' in registry_html
    assert 'Registry Instance · 6' not in registry_html

    # Vault uses the same canonical IntegrationInstance integer-key contract.
    vault_html = str(
        component.consumer_asset_identity(
            'Vault X300',
            'vault_instance',
            metadata='42',
            type_label='Vault Instance',
            metadata_is_key=True,
        )
    )
    assert '>Vault X300</p>' in vault_html
    assert '>Asset ID:</span>' in vault_html
    assert '<span class="font-mono">42</span>' in vault_html
    assert 'data-lucide="key-round"' in vault_html

    storage_key = 'c0e9f10c-8b25-49d2-b5e1-116c06f3a289'
    storage_html = str(
        component.consumer_asset_identity(
            'MinIO X300',
            'object_storage_system',
            metadata=storage_key,
            type_label='Object Storage System',
            metadata_is_key=True,
        )
    )
    assert 'Asset ID:' not in storage_html
    assert storage_key in storage_html
    assert 'data-lucide="database"' in storage_html


def test_provider_workspace_dialog_renders_one_launcher_and_preserves_all_domain_destinations() -> None:
    from flask import render_template_string, url_for

    from app import create_app
    from app.integrations.domain_service import _integration_type_rows
    from app.integrations.kernel.registry import registry
    from app.integrations.taxonomy import ordered_domain_definitions

    app = create_app('testing')
    template = (
        '{% import "integrations/components/_provider_workspace_actions.html" as actions %}'
        '{{ actions.render(domain, rows, false) }}'
    )
    with app.test_request_context('/integrations/orchestration'):
        for domain in ordered_domain_definitions():
            modules = tuple(module for module in registry.all() if module.domain_key == domain.key)
            rows = _integration_type_rows(modules, [], [])
            assert rows, domain.key
            rendered = render_template_string(template, domain=domain, rows=rows)
            dialog_id = f'integration-{domain.key}-provider-workspaces'
            assert rendered.count('data-kaori-provider-workspaces-trigger') == 1
            assert rendered.count(f'id="{dialog_id}"') == 1
            assert f'aria-controls="{dialog_id}"' in rendered
            assert 'data-kaori-native-dialog' in rendered
            assert 'x-model="query"' in rendered
            assert 'No Matching Workspaces' in rendered
            assert 'data-kaori-provider-workspace-row="openbao"' not in rendered
            assert rendered.count('data-kaori-provider-workspace-description') == len(rows)
            for row in rows:
                assert f'data-kaori-provider-workspace-row="{row["key"]}"' in rendered
                assert f'href="{url_for(row["workspace_endpoint"])}"' in rendered
                registration = url_for('integrations.choose_integration_provider', integration_type=row['key'])
                assert f'href="{registration}"' in rendered


def test_provider_workspace_dialog_scales_and_preserves_conditional_openbao() -> None:
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    env.globals['url_for'] = lambda endpoint, **params: (
        '/' + endpoint + ('/' + params['integration_type'] if 'integration_type' in params else '')
    )
    render = env.get_template('integrations/components/_provider_workspace_actions.html').module.render
    domain = {'key': 'secrets_management', 'label': 'Secrets Management'}
    rows = [
        {
            'key': 'secrets_pki' if index == 0 else f'provider_{index}',
            'label': f'Provider {index}',
            'runtime_label': f'Provider {index}',
            'capability_label': 'Secrets & PKI',
            'description': 'Registered provider workspace.',
            'icon': 'key-round',
            'workspace_endpoint': f'provider_{index}.index',
        }
        for index in range(20)
    ]
    disabled = str(render(domain, rows, False))
    enabled = str(render(domain, rows, True))
    assert disabled.count('data-kaori-provider-workspaces-trigger') == 1
    assert enabled.count('data-kaori-provider-workspaces-trigger') == 1
    assert disabled.count('data-kaori-provider-workspace-row=') == 20
    assert enabled.count('data-kaori-provider-workspace-row=') == 21
    assert 'href="/openbao.index"' not in disabled
    assert enabled.count('href="/openbao.index"') == 1
    assert enabled.count('href="/integrations.choose_integration_provider/') == 20
    assert not str(render(domain, [], True)).strip()


def test_provider_workspace_dialog_copy_is_compact_and_preserves_natural_wrapping() -> None:
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    component = env.get_template('integrations/components/_provider_workspace_actions.html').module
    keys = (
        'container_orchestrator',
        'configuration_automation',
        'metrics_source',
        'alert_source',
        'object_storage',
        'registry',
        'secrets_pki',
        'source_control',
        'openbao',
        'future_provider',
    )
    for key in keys:
        description = str(component.workspace_description(key)).strip()
        assert len(description) <= 50, key
        assert description.endswith('.'), key
        assert '\n' not in description
    assert str(component.workspace_description('container_orchestrator')).strip() == (
        'Cluster API access and runtime evidence.'
    )
    source = read('app/templates/integrations/components/_provider_workspace_actions.html')
    assert '{{ item.description }}' not in source
    assert 'truncate' not in source
    assert 'whitespace-nowrap' not in source
