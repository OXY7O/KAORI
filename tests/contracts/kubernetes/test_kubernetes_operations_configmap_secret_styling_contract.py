import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = ROOT / 'app/templates'


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_management_landings_use_flat_operational_workflow_catalog() -> None:
    component = read('app/templates/components/operational_workflow_card.html')
    catalog = read('app/templates/components/operational_workflow_catalog.html')
    assert 'border-t border-outline-subtle' in component
    assert 'first:border-t-0' in component
    assert 'hover:bg-surface-hover' in component
    assert '{{ table_ui.block_classes() }}' in catalog
    assert 'Validation Boundary' not in component
    assert 'Authority Boundary' not in component

    for relative in (
        'app/templates/kubernetes/operations/configmaps/index.html',
        'app/templates/kubernetes/operations/secrets/index.html',
    ):
        source = read(relative)
        assert 'operation_evidence_boundary.html' in source
        assert 'operational_workflow_card.html' in source
        assert 'operational_workflow_catalog.html' in source
        assert 'workflow_catalog.render' in source
        assert 'min-h-[23rem]' not in source


def test_reviewed_crud_and_protected_reveal_use_form_with_right_context() -> None:
    pages = (
        'configmaps/create.html',
        'configmaps/update.html',
        'configmaps/delete.html',
        'secrets/create.html',
        'secrets/replace.html',
        'secrets/delete.html',
        'secrets/reveal.html',
    )
    for relative in pages:
        source = (TEMPLATES / 'kubernetes' / 'operations' / relative).read_text(encoding='utf-8')
        assert 'operation_evidence_boundary.html' in source
        assert 'data-kubernetes-operation-layout="form-context-v1"' in source
        assert 'components/form_with_context_rail.html' in source
        assert 'form_context.layout_classes()' in source
        assert 'form_context.rail_classes()' in source
        assert 'info_flow.html' in source
        assert 'information_guide_card.html' in source


def test_configmap_creation_flow_uses_compact_helper_copy() -> None:
    source = read('app/templates/kubernetes/operations/configmaps/create.html')
    assert 'Definition flow to one audited live ConfigMap.' in source
    assert 'How a proposed definition becomes one audited live ConfigMap.' not in source


def test_reviewed_crud_moves_workflow_guidance_to_right_context() -> None:
    for relative in (
        'app/templates/kubernetes/operations/configmaps/create.html',
        'app/templates/kubernetes/operations/configmaps/update.html',
        'app/templates/kubernetes/operations/configmaps/delete.html',
        'app/templates/kubernetes/operations/secrets/create.html',
        'app/templates/kubernetes/operations/secrets/replace.html',
        'app/templates/kubernetes/operations/secrets/delete.html',
        'app/templates/kubernetes/operations/secrets/reveal.html',
    ):
        source = read(relative)
        assert 'workflow_control(' not in source
        assert 'information_guide_card.html' in source
        assert 'info_flow.html' in source

    component = read('app/templates/components/kubernetes_operation_ui.html')
    assert 'data-kubernetes-operation-workflow' in component
    assert 'data-kubernetes-operation-guardrails' in component
    assert 'point_flow.render' in component
    assert 'embedded=true' in component


def test_single_tls_rotation_uses_full_width_integrated_workspace() -> None:
    source = read('app/templates/kubernetes/operations/secrets/tls_rotate.html')
    assert 'context_rail.html' not in source
    assert 'Replacement Certificate Pair & Validation' in source
    assert 'embedded=true' in source
    assert 'Controlled Rotation & Governance Posture' in source
    assert 'operational_point_flow.html' in source
    assert 'TLS Certificate Posture' in source
    assert 'Open Certificate Details' in source


def test_secret_create_uses_reusable_choice_and_entry_components() -> None:
    source = read('app/templates/kubernetes/operations/secrets/create.html')
    configmap_editor = read('app/templates/kubernetes/operations/configmaps/_entries_editor.html')
    assert 'components/choice_card_group.html' in source
    assert 'choice_cards.option(' in source
    assert 'lg:grid-cols-3' in source
    assert 'xl:grid-cols-5' not in source
    assert 'components/structured_entry_editor.html' in source
    assert 'entry_editor.row_classes' in source
    assert 'components/structured_entry_editor.html' in configmap_editor
    assert 'Target & Identity' in source
    assert 'grid gap-5 md:grid-cols-2' in source
    assert 'lg:grid-cols-2 xl:grid-cols-4' not in source


def test_operation_permission_and_classification_are_separate() -> None:
    component = read('app/templates/components/operational_workflow_card.html')
    assert "'Available' if allowed else 'Restricted'" in component
    assert 'metadata_label(classification' in component
    assert "status_label('Protected'" not in component


def test_operation_templates_use_canonical_control_geometry() -> None:
    operation_root = TEMPLATES / 'kubernetes' / 'operations'
    for template in operation_root.rglob('*.html'):
        source = template.read_text(encoding='utf-8')
        assert 'min-h-[23rem]' not in source, template
        assert 'text-[10px]' not in source, template
        assert 'text-[11px]' not in source, template
        assert 'tracking-[0.' not in source, template


def test_bulk_tls_rotation_uses_full_width_workflow_control() -> None:
    source = read('app/templates/kubernetes/operations/secrets/tls_rotation.html')
    assert 'secret_ui.workflow_control(' in source
    assert 'Controlled Bulk TLS Rotation' in source
    assert 'view_more_content.html' not in source
    assert 'view_more.render(' not in source
    assert 'context_rail.html' not in source
    assert 'data-validation-apply' in source


def test_operation_catalog_owns_a_stable_action_column() -> None:
    component = read('app/templates/components/operational_workflow_card.html')
    assert 'minmax(12rem,0.56fr)' in component
    assert 'lg:justify-self-stretch' in component
    assert "action_button.classes('secondary', false) }} w-full justify-center" in component
    assert 'min-h-9 w-full items-center justify-center' in component


def test_live_target_selectors_keep_consistent_helper_context() -> None:
    configmap_create = read('app/templates/kubernetes/operations/configmaps/create.html')
    configmap_workspace = read('app/templates/kubernetes/operations/configmaps/_workspace.html')
    secret_create = read('app/templates/kubernetes/operations/secrets/create.html')
    secret_namespace = read('app/templates/kubernetes/operations/secrets/_namespace_field.html')
    secret_replace = read('app/templates/kubernetes/operations/secrets/replace.html')
    secret_delete = read('app/templates/kubernetes/operations/secrets/delete.html')
    secret_reveal = read('app/templates/kubernetes/operations/secrets/reveal.html')

    assert (
        'Select one registered cluster, one live namespace, and a create-only Kubernetes object name.'
        in configmap_create
    )
    assert 'No live namespace is available for the selected cluster.' in configmap_workspace
    assert 'No ConfigMap currently exists in this live namespace.' in configmap_workspace
    assert 'Bind this create-only request to one live namespace and a new Kubernetes Secret name.' in secret_create
    assert 'Live namespace lookup failed' in secret_namespace
    assert 'Cluster and Namespace choices come from the selected live Kubernetes target.' in secret_replace
    assert 'Cluster and Namespace choices come from the selected live Kubernetes target.' in secret_delete
    assert 'Only protected clusters and policy-enabled namespaces are selectable.' in secret_reveal


def test_operation_hero_copy_keeps_explicit_live_validation_boundaries() -> None:
    configmap_routes = read('app/kubernetes/operations/configmaps/routes.py')
    secret_routes = read('app/kubernetes/operations/secrets/crud_routes.py')
    reveal_routes = read('app/kubernetes/operations/secrets/reveal_routes.py')
    tls_routes = read('app/kubernetes/operations/secrets/tls_routes.py')

    assert 'Manage ConfigMaps through validated, auditable workflows in KAORI.' in configmap_routes
    assert 'Preview and validate one ConfigMap update before applying safely.' in configmap_routes
    assert 'Validate the live ConfigMap target before governed removal.' in configmap_routes
    assert 'Create one validated Secret without persisting sensitive values.' in secret_routes
    assert 'Replace selected Secret keys without reading current values.' in secret_routes
    assert 'Validate the exact Secret target before confirming governed removal.' in secret_routes
    assert 'Reveal one Secret key through protected, audited access in KAORI.' in reveal_routes
    assert 'Validate a certificate pair before controlled TLS Secret rotation.' in tls_routes


def test_secret_operation_surface_debt_uses_shared_style_authorities() -> None:
    semantic_templates = (
        'app/templates/kubernetes/operations/secrets/_delete_target.html',
        'app/templates/kubernetes/operations/secrets/_replace_content_form.html',
        'app/templates/kubernetes/operations/secrets/_reveal_pending_approvals.html',
        'app/templates/kubernetes/operations/secrets/_reveal_value.html',
        'app/templates/kubernetes/operations/secrets/_update_preview.html',
        'app/templates/kubernetes/operations/secrets/create.html',
        'app/templates/kubernetes/operations/secrets/tls_rotation.html',
    )
    shared_shell_templates = (
        'app/templates/kubernetes/operations/secrets/create.html',
        'app/templates/kubernetes/operations/secrets/tls_rotation.html',
    )
    baseline = json.loads(read('docs/architecture/ui-style-debt-baseline.json'))
    callout = read('app/templates/components/operational_callout.html')

    assert 'macro semantic_hover_border_classes' in callout

    for relative in semantic_templates:
        source = read(relative)
        assert 'border-status-' not in source
        assert relative not in baseline['files']
        if relative.endswith('_reveal_pending_approvals.html'):
            assert 'components/table.html' in source
            assert 'components/table_registry.html' in source
            assert 'table_ui.block_classes(allow_overflow=true)' in source
            assert 'table_registry.footer(' in source
        elif relative.endswith('/create.html'):
            assert 'components/choice_card_group.html' in source
            assert 'choice_cards.option(' in source
            assert 'components/information_guide_card.html' in source
            assert "information_guide_card.render('Secret Data Safety Contract'" in source
            assert 'data-validation-apply' in source
            assert 'secret_ui.action_bar(' in source
        elif relative.endswith('tls_rotation.html'):
            assert 'components/kubernetes_operation_ui.html' in source
            assert 'secret_ui.surface_shell_classes' in source
        else:
            assert 'components/operational_callout.html' in source
            assert 'operational_callout.semantic_border_classes(' in source

    for relative in shared_shell_templates:
        source = read(relative)
        assert 'components/kubernetes_operation_ui.html' in source
        assert 'secret_ui.surface_shell_classes' in source
        assert 'overflow-hidden rounded-xl border border-outline-default bg-surface-card shadow-sm' not in source


def test_secret_replacement_title_help_uses_canonical_guide_trigger() -> None:
    """The selected Secret header owns guidance; field-level ? tips stay unchanged."""
    source = read('app/templates/kubernetes/operations/secrets/_replace_content_form.html')
    component = read('app/templates/components/info_tip.html')

    heading = '<h2 class="text-xs font-semibold text-content-primary">{{ target.name }}</h2>'
    trigger = "info_tip.render('secret-replace-content-guidance-tip'"
    assert source.count(heading) == 1
    assert source.count(trigger) == 1

    header_help = source[source.index(heading) : source.index(') }}', source.index(trigger)) + 4]
    assert header_help.index(heading) < header_help.index(trigger)
    assert "placement='right'" in header_help
    assert "variant='guide'" in header_help
    assert 'How hidden values and submitted replacement fields are handled' in header_help
    assert 'secret_replace_content_info' in header_help
    assert 'Patch selected keys only' in source
    assert "guide_variant = variant == 'guide' and not button_text" in component
    assert "variant='icon'" in component


def test_live_target_forms_reuse_reserved_label_geometry() -> None:
    root = 'app/templates/kubernetes/operations/'
    cases = {
        'configmaps/_workspace.html': ('Cluster', 'Namespace', 'ConfigMap'),
        'secrets/create.html': ('Cluster', 'Secret Name', 'Mutability'),
        'secrets/_namespace_field.html': ('Namespace',),
        'secrets/replace.html': ('Cluster',),
        'secrets/delete.html': ('Cluster',),
        'secrets/_replace_target_workspace.html': ('Namespace', 'Secret'),
        'secrets/_delete_target_workspace.html': ('Namespace', 'Secret'),
    }
    for path, labels in cases.items():
        source = read(root + path)
        for label in labels:
            assert (
                f'form_field.label_row("{label}")' in source
                or f"form_field.label_row('{label}', 'Live', 'normal', 'radio')" in source
            )
        assert 'form_field.select_classes()' in source
    replacement = read(root + 'secrets/_replace_target_workspace.html')
    assert '{% if namespace and not targets and not selection_error %}' in replacement
    assert 'No supported live Secret was found in this namespace.' in replacement
    assert 'No live Secrets available' in replacement
    assert 'live_lookup.warning' in replacement


def test_ssh_material_and_operation_registry_guides_follow_existing_patterns() -> None:
    root = 'app/templates/kubernetes/operations/secrets/'
    create = read(root + 'create.html')
    ssh = create.split('x-show="secretType === \'ssh-auth\'"', 1)[1].split('</section>', 1)[0]
    assert 'border-dashed border-outline-strong bg-surface-hover' in ssh
    assert 'bg-status-warning-soft' not in ssh
    assert 'name="ssh_private_key_file"' in ssh
    assert 'name="ssh_private_key"' in ssh
    assert ssh.count(':disabled="secretType !== \'ssh-auth\'"') == 2
    assert 'autocomplete="off"' in ssh
    for path, guide_id in (
        ('_reveal_request_status.html', 'my-reveal-requests-guide'),
        ('_reveal_pending_approvals.html', 'pending-reveal-approvals-guide'),
        ('_bulk_target_table.html', 'bulk-tls-target-guide'),
    ):
        source = read(root + path)
        assert f"guide=info_tip.render('{guide_id}'" in source
        assert "variant='guide'" in source
        assert 'allow_overflow=true' in source
    rotation = read(root + 'tls_rotation.html')
    assert "info_id='bulk-tls-upload-guide'" in rotation
    assert "section_intro.render('TLS Rotation Targets'" in rotation
    assert 'result_count=payload.pagination.total_items' in read(root + '_bulk_target_table.html')
