from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(path: str) -> str:
    return (ROOT / path).read_text()


def test_observability_coverage_uses_asset_language_and_route_owned_authorization() -> None:
    coverage = read('app/templates/components/integration_coverage_content.html')
    registry = read('app/templates/integrations/components/_provider_registry.html')
    assert "item_label='Assets'" in coverage or 'item_label="Assets"' in coverage
    assert 'Consumer Asset' in registry
    assert 'empty_state_show_admin_required' not in coverage
    assert 'empty_state_permission' not in coverage


def test_observability_empty_registry_actions_do_not_duplicate_route_authz() -> None:
    metrics_source = read('app/templates/integrations/observability/metrics_source/partials/_inventory_content.html')
    alertmanager = read(
        'app/templates/integrations/observability/alert_source/providers/alertmanager/partials/_inventory_content.html'
    )

    assert 'Register Metrics Source' in metrics_source
    assert 'integrations.select_metrics_source_provider' in metrics_source
    assert 'Register Connection' in alertmanager
    for text in (metrics_source, alertmanager):
        assert 'empty_state_show_admin_required' not in text
        assert 'empty_state_permission' not in text


def test_minio_registration_matches_connection_test_interaction_contract() -> None:
    template = read('app/templates/integrations/storage/object_storage/providers/minio/instance_form.html')
    routes = read('app/integrations/storage/object_storage/providers/minio/application/routes.py')
    assert 'connection_validation_header.render(' in template
    assert 'minio-connection-test-loading' in template
    assert 'minio-connection-test-result' in template
    assert 'minio.test_new_instance_connection' in template
    assert 'x-on:minio-connection-tested.window' in template
    assert 'integrations/components/_provider_registration_hero.html' in template
    assert 'Register Connection' in template
    assert 'def test_new_instance_connection' in routes
    assert 'minio-connection-tested' in routes


def test_provider_registration_heroes_share_one_canonical_contract() -> None:
    shared = read('app/templates/integrations/components/_provider_registration_hero.html')
    registrations = {
        'Kubernetes': read('app/templates/kubernetes/cluster/add.html'),
        'Metrics Source': read('app/templates/integrations/observability/metrics_source/instance_form.html'),
        'Alertmanager': read(
            'app/templates/integrations/observability/alert_source/providers/alertmanager/instance_form.html'
        ),
        'MinIO': read('app/templates/integrations/storage/object_storage/providers/minio/instance_form.html'),
    }

    for marker in (
        'data-kaori-provider-registration-hero',
        'Registration Posture',
        'Pre-Save Requirements',
        'Draft',
        'Before Save',
        'Test Connection',
        'Registration reuses the verified payload',
        'After Save',
        'Full Validation',
        'Then establish provider readiness',
        'Back to Registry',
    ):
        assert marker in shared

    for provider, template in registrations.items():
        assert 'integrations/components/_provider_registration_hero.html' in template, provider
        assert 'provider_registration_hero.render(' in template, provider

    assert 'Register Kubernetes Connection' in registrations['Kubernetes']
    assert 'Add Kubernetes Connection' not in registrations['Kubernetes']
    assert "'Register ' ~ metrics_source_label ~ ' Connection'" in registrations['Metrics Source']
    assert 'Register Alertmanager Connection' in registrations['Alertmanager']
    assert 'Register MinIO Connection' in registrations['MinIO']


def test_provider_registration_context_is_shared_and_limited_to_two_context_surfaces() -> None:
    shared = read('app/templates/integrations/components/_provider_registration_context.html')
    registrations = {
        'Kubernetes': read('app/templates/kubernetes/cluster/add.html'),
        'Metrics Source': read('app/templates/integrations/observability/metrics_source/instance_form.html'),
        'Alertmanager': read(
            'app/templates/integrations/observability/alert_source/providers/alertmanager/instance_form.html'
        ),
        'MinIO': read('app/templates/integrations/storage/object_storage/providers/minio/instance_form.html'),
    }

    assert 'data-kaori-provider-registration-context' in shared
    assert 'info_flow.render(' in shared
    assert 'related_page_card.render(' in shared
    assert 'Related Operational Workspace' in shared
    assert 'information_guide_card' not in shared
    assert 'context_guidance_card' not in shared

    for provider, template in registrations.items():
        assert 'integrations/components/_provider_registration_context.html' in template, provider
        assert 'provider_registration_context.render(' in template, provider

    assert 'Kubernetes RBAC & Access Contract' not in registrations['Kubernetes']
    assert 'Connection Identity & Contract' not in registrations['Metrics Source']
    assert 'After Registration' not in registrations['Metrics Source']
    assert 'Connection Identity & Contract' not in registrations['Alertmanager']
    assert 'After Registration' not in registrations['Alertmanager']
    assert 'Connection Identity & Contract' not in registrations['MinIO']
    assert 'After Registration' not in registrations['MinIO']


def test_frontpage_refactor_keeps_overview_and_kubernetes_filter_contracts_typed() -> None:
    routes = read('app/integrations/routes.py')
    frontpage = read('app/integrations/orchestration/container_orchestrator/frontpage.py')

    overview_call = routes.split('def overview()', 1)[1].split('def _render_domain_page', 1)[0]
    for retired_argument in (
        'coverage_query=',
        'coverage_environment=',
        'coverage_status=',
        'coverage_page=',
        'coverage_per_page=',
    ):
        assert retired_argument not in overview_call

    assert 'OperationalPosture' in frontpage
    assert 'def _provider_posture(source: Any | None, binding: Any | None) -> OperationalPosture:' in frontpage
    assert 'def _inventory_coverage(readiness: str) -> OperationalPosture:' in frontpage
    assert 'tuple[OperationalPosture, OperationalPosture, OperationalPosture]' in frontpage


def test_provider_registration_actions_and_placeholders_are_consistent() -> None:
    kubernetes = read('app/templates/kubernetes/cluster/add.html') + read(
        'app/templates/kubernetes/cluster/partials/_form.html'
    )
    kubernetes_form = read('app/kubernetes/cluster/forms.py')
    metrics_source = read('app/templates/integrations/observability/metrics_source/instance_form.html')
    metrics_source_form = read('app/integrations/observability/metrics_source/application/forms.py')
    alertmanager = read(
        'app/templates/integrations/observability/alert_source/providers/alertmanager/instance_form.html'
    )
    minio = read('app/templates/integrations/storage/object_storage/providers/minio/instance_form.html')
    minio_form = read('app/integrations/storage/object_storage/providers/minio/application/forms.py')

    shared_actions = read('app/templates/integrations/components/_provider_registration_actions.html')
    for marker in (
        'data-kaori-provider-registration-actions',
        'border-t border-outline-subtle bg-surface-subtle',
        'rounded-lg border border-outline-subtle bg-surface-card',
        'Connection Test Required',
        'Complete Test Connection before registration.',
        'Connection Verified',
        'Verified connection payload is ready to register.',
        'x-bind:disabled="!connectionVerified"',
        'Cancel',
        'Register Connection',
    ):
        assert marker in shared_actions
    assert 'rounded-xl border border-outline-default bg-surface-card shadow-sm' not in shared_actions

    for provider, template in {
        'Kubernetes': kubernetes,
        'Metrics Source': metrics_source,
        'Alertmanager': alertmanager,
        'MinIO': minio,
    }.items():
        assert 'integrations/components/_provider_registration_actions.html' in template, provider
        assert 'provider_registration_actions.render(' in template, provider
        assert 'Run Test Connection successfully before KAORI enables Register Connection.' not in template, provider

    assert "'Connection Name'" in kubernetes_form
    assert "'placeholder': 'Kubernetes Production'" in kubernetes_form
    assert "'placeholder': 'Operational purpose and ownership context'" in kubernetes_form

    assert "'Connection Name'" in metrics_source_form
    assert "'placeholder': 'Production Metrics'" in metrics_source_form
    assert "'placeholder': 'https://metrics.example.internal'" in metrics_source_form
    assert "'placeholder': 'service-account'" in metrics_source_form
    assert "'placeholder': 'Enter bearer token'" in metrics_source_form
    assert 'Enter password' in metrics_source

    assert 'Connection Name</label>' in alertmanager
    assert 'placeholder="Alertmanager Production"' in alertmanager
    assert 'placeholder="Operational purpose and ownership context"' in alertmanager
    assert 'placeholder="https://alertmanager.example.internal"' in alertmanager
    assert 'placeholder="service-account"' in alertmanager
    assert 'Enter password' in alertmanager
    assert 'Enter bearer token' in alertmanager
    for retired_microcopy in (
        'Use a stable operational name',
        'What this controls:',
        'Allowed range: 1–30 seconds.',
        'Do not append',
    ):
        assert retired_microcopy not in alertmanager

    assert "'placeholder': 'MinIO Production'" in minio_form
    assert "'placeholder': 'Operational purpose and ownership context'" in minio_form
    assert "'placeholder': 'https://minio.example.internal'" in minio_form
    assert "'placeholder': 'minio-reader'" in minio_form
    assert "'placeholder': 'Enter secret key'" in minio_form


def test_ansible_registration_uses_existing_actions_with_source_specific_copy() -> None:
    actions = read('app/templates/integrations/components/_provider_registration_actions.html')
    ansible = read('app/templates/integrations/orchestration/configuration_automation/providers/ansible/form.html')
    minio = read('app/templates/integrations/storage/object_storage/providers/minio/instance_form.html')

    # Existing providers retain their default Test Connection wording and proof state.
    for default in (
        'required_title="Connection Test Required"',
        'verified_title="Connection Verified"',
        'required_description="Complete Test Connection before registration."',
        'verified_description="Verified connection payload is ready to register."',
        'x-bind:disabled="!connectionVerified"',
    ):
        assert default in actions
    assert 'provider_registration_actions.render(' in minio

    # Ansible supplies truthful source-check wording without creating a separate footer.
    assert 'integrations/components/_provider_registration_actions.html' in ansible
    assert 'registration_actions.render(' in ansible
    assert 'required_title="Source Validation Required"' in ansible
    assert 'verified_title="Source Validated"' in ansible
    assert 'register_label="Save Changes" if configure_mode else "Save Connection"' in ansible
    assert 'submit_name="action"' in ansible
    assert 'submit_value="save"' in ansible
    assert 'connectionVerified:' in ansible
    assert "this.$refs.connectionProof.value = ''" in ansible
    assert 'connection_validation_header.render(' in ansible
    assert 'registration_context.render(' in ansible


def test_minio_connection_test_separates_s3_access_from_product_identity() -> None:
    client = read('app/integrations/storage/object_storage/providers/minio/client.py')
    s3_adapter = read('app/integrations/storage/object_storage/adapters/s3/client.py')
    service = read('app/integrations/storage/object_storage/providers/minio/application/service.py')
    routes = read('app/integrations/storage/object_storage/providers/minio/application/routes.py')
    adapter = read('app/integrations/storage/object_storage/providers/minio/adapter.py')

    assert 'client.list_buckets()' in s3_adapter
    assert 'list_s3_buckets(' in client
    assert 's3:ListAllMyBuckets' in client
    assert '/minio/health/live' in client
    assert 'identity_evidence' in client
    assert 'def _client_error_message' in client
    assert 'def _probe_minio_liveness' in client
    assert "if result.product != 'minio'" not in service
    assert 'Product identity and release compatibility remain authoritative Core Validation evidence' in service
    assert 'message=str(exc)' in routes
    assert 'identity_evidence' in adapter


def test_edit_connection_pages_keep_only_flow_and_related_workspace_context() -> None:
    edit_templates = {
        'Kubernetes': read('app/templates/kubernetes/cluster/edit.html'),
        'Metrics Source': read('app/templates/integrations/observability/metrics_source/instance_form.html'),
        'Alertmanager': read(
            'app/templates/integrations/observability/alert_source/providers/alertmanager/instance_form.html'
        ),
        'MinIO': read('app/templates/integrations/storage/object_storage/providers/minio/instance_form.html'),
    }
    for provider, source in edit_templates.items():
        assert 'provider_registration_context.render(' in source, provider
        assert 'information_guide_card.render(' not in source, provider
        assert 'context_guidance_card.render(' not in source, provider


def test_metrics_source_and_alertmanager_detail_configuration_link_to_edit_pages() -> None:
    metrics_source = read('app/templates/integrations/observability/metrics_source/partials/_detail_configuration.html')
    alertmanager = read(
        'app/templates/integrations/observability/alert_source/providers/alertmanager/partials/_detail_configuration.html'
    )
    shared = read('app/templates/integrations/components/_provider_configuration_contract.html')
    prom_routes = read('app/integrations/observability/metrics_source/application/routes.py')
    am_routes = read('app/integrations/observability/alert_source/providers/alertmanager/application/routes.py')

    assert 'Configure Connection' in shared
    assert 'url_for("metrics.edit_instance"' in metrics_source
    assert 'url_for("alertmanager.edit_instance"' in alertmanager
    assert "@metrics_bp.route('/instances/<int:instance_id>/edit'" in prom_routes
    assert "@alertmanager_bp.route('/instances/<int:instance_id>/edit'" in am_routes


def test_prometheus_registration_reuses_compact_shared_guidance_and_aligned_contract_cards() -> None:
    from jinja2 import Environment

    metrics = read('app/templates/integrations/observability/metrics_source/instance_form.html')
    context = read('app/templates/integrations/components/_provider_registration_context.html')
    flow = read('app/templates/components/info_flow.html')
    related = read('app/templates/components/related_page_card.html')
    toggle = read('app/templates/components/operational_toggle.html')
    Environment().parse(metrics)

    # Three highlighted lines retain their operational gate/authority.
    assert 'flow_note="Test Connection must pass before registration."' in metrics
    assert '"One source supports independent asset bindings."' in metrics
    assert "'Disabled sources stay stored, not resolved.'" in metrics
    assert 'Registration requires a successful Test Connection' not in metrics
    assert 'One metrics source can serve multiple managed assets through' not in metrics
    assert 'Disabled connections stay stored but are excluded from scope resolution.' not in metrics
    assert 'Register Connection' in metrics
    assert 'connectionVerified' in metrics
    assert 'x-bind:disabled="!connectionVerified"' in read(
        'app/templates/integrations/components/_provider_registration_actions.html'
    )

    # Shared components still own the flow note, related workspace and toggle.
    assert 'info_flow.render(' in context
    assert 'related_page_card.render(' in context
    assert '{% if note %}' in flow
    assert '{% if boundary %}' in related
    assert 'caller()' in toggle
    assert metrics.count('provider_registration_context.render(') == 2

    # The two cards use a common grid and surface hierarchy.
    assert 'grid items-stretch gap-4 md:grid-cols-2' in metrics
    assert (
        metrics.count(
            'flex h-full min-w-0 flex-col rounded-lg border border-outline-subtle bg-surface-subtle px-4 py-3'
        )
        == 3
    )
    assert metrics.count('mt-3 border-t border-outline-subtle pt-2') == 3
    assert 'flex-1 text-xs leading-5 text-content-secondary' in metrics
    assert 'Provider identity is immutable.' in metrics
    assert 'Contract · Prometheus HTTP API v1 / PromQL' in metrics
    assert "required=provider.version_detection_mode == 'manual'" in metrics
    assert 'form.compatibility_profile_override' in metrics
    assert "provider.adapter_key|replace('_', ' ') |title" in metrics


def test_provider_registration_and_metrics_validation_guidance_stays_concise() -> None:
    kubernetes_add = read('app/templates/kubernetes/cluster/add.html')
    kubernetes_edit = read('app/templates/kubernetes/cluster/edit.html')
    metrics_source = read('app/templates/integrations/observability/metrics_source/instance_form.html')
    metrics_validation = read(
        'app/templates/integrations/observability/metrics_source/partials/_detail_validation_content.html'
    )

    assert 'Review coverage, API readiness, and bindings.' in kubernetes_add
    assert (
        'Kubernetes owns live cluster state. KAORI governs connection readiness, synchronized evidence, and consumer bindings.'
        in kubernetes_add
    )
    assert 'Review coverage, API readiness, and bindings.' in kubernetes_edit
    assert (
        'Kubernetes owns live resources and API authorization. KAORI governs provider readiness, normalized evidence, and consumer resolution.'
        in kubernetes_edit
    )

    assert (
        'Provider identity is immutable. Bindings use the global Metrics Source contract; adapter and query-language details remain provider-defined.'
        in metrics_source
    )
    assert 'One source supports independent asset bindings.' in metrics_source
    assert (
        'executes queries; the source owns collection and retention. KAORI governs readiness, bindings, and resolution.'
        in metrics_source
    )

    assert (
        'Validate compatibility and Prometheus/PromQL core; consumer contracts stay in Bindings & Consumers.'
        in metrics_validation
    )
    assert 'Core APIs set readiness; bindings own consumer evidence.' in metrics_validation
