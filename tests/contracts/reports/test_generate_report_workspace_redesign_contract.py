from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / 'app/templates/reports/generate/index.html'
RUNTIME = ROOT / 'app/static/js/reports/generate.js'
SERVICE = ROOT / 'app/reports/generate/service.py'


def read(path: Path) -> str:
    return path.read_text(encoding='utf-8')


def test_generate_report_uses_canonical_hero_and_guided_wizard_workspace() -> None:
    source = read(TEMPLATE)

    assert 'page_hero.shell_classes()' in source
    assert 'page_hero.layout_classes()' in source
    assert 'page_hero.content_classes()' in source
    assert 'page_hero.context_card(' in source
    assert 'Infrastructure Asset Scope' in source
    assert 'Catalog-Driven Contract' in source
    assert 'Queued Artifact Generation' in source
    assert 'data-generate-report-workspace="wizard"' in source
    assert 'data-generate-wizard="true"' in source
    assert 'Build Governed Report' in source
    assert 'Nothing is saved or queued until the final Review &amp; Queue step.' in source
    assert 'data-report-builder-progress="true"' not in source
    assert 'Report Builder' not in source
    assert 'xl:grid-cols-[minmax(0,1fr)_360px]' not in source
    assert 'xl:sticky xl:top-5 xl:self-start' not in source


def test_report_selection_is_compact_catalog_select_not_card_wall() -> None:
    source = read(TEMPLATE)

    assert 'id="report-type-select"' in source
    assert 'payload.report_type_groups' in source
    assert 'data-report-contract-group="{{ group.key }}"' in source
    assert '{% for option in group.options %}' in source
    assert 'id="selected-template-summary"' in source
    assert 'data-report-type-card=' not in source
    assert 'data-report-family-filter=' not in source
    assert 'id="report-type-card-grid"' not in source
    assert 'class="sr-only"' not in source.split('id="report-type-select"', 1)[0][-300:]
    assert 'Report Type Guide' not in source


def test_generate_report_uses_five_step_guided_wizard_with_final_review() -> None:
    source = read(TEMPLATE)

    for marker in (
        'data-generate-step="report"',
        'data-generate-step="scope"',
        'data-generate-step="artifact"',
        'data-generate-step="content"',
        'data-generate-step="summary"',
    ):
        assert marker in source

    for step in range(1, 6):
        assert f'data-wizard-panel="{step}"' in source

    assert 'data-wizard-step-button="{{ step_number }}"' in source
    assert 'aria-controls="generate-wizard-step-{{ step_number }}"' in source
    assert 'data-generate-wizard-navigation="true"' in source
    assert 'id="wizard-back-button"' in source
    assert 'id="wizard-next-button"' in source
    assert 'id="generate-report-button"' in source
    assert 'Report Contract' in source
    assert 'Infrastructure Scope' in source
    assert 'Artifact Contract' in source
    assert 'Report Content' in source
    assert 'Review &amp; Queue' in source
    assert 'Confirm the complete request contract.' in source
    assert 'aria-label="Request readiness"' in source
    assert source.index('data-report-request-summary="true"') < source.index('preview-eligibility-status')
    assert 'Create &amp; Queue Report' in source
    assert 'mt-5 space-y-4' in source
    assert 'What This Step Controls' in source
    assert 'Publication Readiness' in source
    assert 'Content Contract' in source
    assert 'What Happens Next' in source
    assert 'xl:grid-cols-2 xl:divide-x xl:divide-outline-default' not in source
    assert 'data-report-builder-progress="true"' not in source


def test_generate_report_removes_duplicate_guide_and_sidebar_content() -> None:
    source = read(TEMPLATE)
    service = read(SERVICE)

    for legacy in (
        'Report Type Guide',
        'Generation Guide',
        'Storage Context',
        'Generation Readiness',
        'Request Preview',
        'Follow the governed request-to-artifact flow.',
    ):
        assert legacy not in source

    assert 'components/info_flow.html' not in source
    assert 'components/related_page_card.html' not in source
    assert "'generation_flow': _get_generation_flow()" not in service
    assert "'report_type_guide_groups': _get_report_type_guide_groups()" not in service
    assert "'recommended_actions': _get_recommended_actions()" not in service
    assert "'readiness': _get_generation_readiness(" not in service
    assert 'def _get_generation_flow' not in service
    assert 'def _get_report_type_guide_groups' not in service
    assert 'def _get_recommended_actions' not in service
    assert 'def _get_generation_readiness' not in service


def test_inventory_sections_are_contract_locked_and_compact() -> None:
    source = read(TEMPLATE)
    runtime = read(RUNTIME)

    assert "payload.selected_report_type.family == 'inventory'" in source
    assert 'Workbook structure is locked by the report contract.' in source
    assert '<input type="hidden" name="sections" value="{{ section.value }}">' in source
    assert 'sm:grid-cols-2' in source
    assert "input.type = 'hidden'" in runtime
    assert "const markerIcon = document.createElement('i')" in runtime
    assert "markerIcon.setAttribute('data-lucide', 'file-spreadsheet')" in runtime
    assert "markerIcon.className = 'h-3.5 w-3.5'" in runtime
    assert "markerIcon.setAttribute('aria-hidden', 'true')" in runtime
    assert 'marker.appendChild(markerIcon)' in runtime
    assert 'input.disabled = inventoryContractLocked' not in runtime
    assert 'setElementVisibility(selectionActions, !inventoryContractLocked)' in runtime
    assert "sectionStateLabel = inventoryContractLocked ? 'Locked' : 'Selected'" in runtime
    assert "selectedCount > 0 ? 'Content Ready' : 'Selection Required'" in runtime


def test_output_format_uses_compact_native_select_and_contract_filtering() -> None:
    source = read(TEMPLATE)
    runtime = read(RUNTIME)

    assert 'id="output-format-select"' in source
    assert 'option.value in payload.selected_report_type.allowed_formats' in source
    assert '{% if not format_allowed %}disabled hidden{% endif %}' in source
    assert 'data-output-format-card=' not in source
    assert 'data-output-format-grid=' not in source
    assert 'option.disabled = !isAllowed' in runtime
    assert 'option.hidden = !isAllowed' in runtime
    assert "option.value !== 'snapshot'" in runtime
    assert "option.value === 'snapshot'" in runtime
    assert 'Selected Artifact' in source
    assert 'Publication Contract' in source
    assert 'data-report-output-contract="true"' in source
    assert 'id="output-format-selected"' in source
    assert 'id="output-format-default"' in source
    assert 'id="output-format-purpose"' in source
    assert 'id="output-format-contract"' in source
    assert 'outputFormatContract.textContent = allowedFormats' in runtime
    assert 'return format.toUpperCase()' in runtime
    assert ".join(' · ')" in runtime


def test_generate_report_uses_semantic_status_tokens_and_preserves_storage_guard() -> None:
    source = read(TEMPLATE)
    runtime = read(RUNTIME)
    service = read(SERVICE)

    assert "operational_callout.semantic_surface_classes('critical')" in source
    assert "operational_callout.semantic_surface_classes('warning')" in source
    assert 'border-rose-200' not in source
    assert 'border-amber-200' not in source
    assert 'payload.generation_allowed' in source
    assert 'storageGenerationReady' in runtime
    assert 'Artifact Storage Needs Review' in source
    assert 'storage_status = get_report_storage_backend_status()' in service
    assert "if not bool(storage_status.get('write_available', False))" in service


def test_wizard_keeps_dynamic_contract_ids_for_runtime_sync() -> None:
    source = read(TEMPLATE)
    runtime = read(RUNTIME)

    for element_id in (
        'report-type-select',
        'report-name-input',
        'cluster-select',
        'namespace-select',
        'period-select',
        'output-format-select',
        'selected-section-list',
        'selected-section-count-badge',
        'preview-report-type',
        'preview-report-name',
        'preview-cluster',
        'preview-namespace',
        'preview-period',
        'preview-output-format',
        'preview-sections',
        'preview-included-sections',
        'readiness-scope-status',
        'readiness-sections-status',
        'preview-eligibility-status',
        'generate-report-button',
        'wizard-back-button',
        'wizard-next-button',
        'wizard-footer-title',
        'wizard-scope-validation',
    ):
        assert f'id="{element_id}"' in source

    assert 'syncReportTypeSummary' in runtime
    assert 'syncOutputFormatMode' in runtime
    assert 'syncPeriodMode' in runtime
    assert 'syncClusterGuard' in runtime
    assert 'renderSectionList' in runtime
    assert 'showWizardStep' in runtime
    assert 'validateWizardStep' in runtime
    assert 'syncWizardNavigation' in runtime


def test_generate_report_typography_and_summary_are_visually_hierarchical() -> None:
    source = read(TEMPLATE)
    runtime = read(RUNTIME)

    for heading in (
        'Report Contract',
        'Infrastructure Scope',
        'Artifact Contract',
        'Report Content',
        'Review &amp; Queue',
    ):
        assert f'class="text-base font-semibold leading-6 text-content-primary">{heading}</h3>' in source

    assert 'text-[10px]' not in source
    assert 'text-[11px]' not in source
    assert 'id="preview-report-type"' in source
    assert 'id="preview-cluster"' in source
    assert 'id="preview-output-format"' in source
    assert 'mt-5 space-y-4' in source
    assert 'Select a specific cluster to load namespace options.' not in source + runtime
    assert 'Cluster selection loads namespace options.' not in source + runtime
    assert 'id="namespace-select-help"' not in source
    assert 'Selected Artifact' in source
    assert 'Publication Contract' in source
    assert 'data-report-output-contract="true"' in source
    assert 'id="output-format-selected"' in source
    assert 'id="output-format-default"' in source
    assert 'id="output-format-purpose"' in source
    assert 'id="output-format-contract"' in source


def test_scope_filters_are_symmetric_and_use_guidance_instead_of_inline_warning() -> None:
    source = read(TEMPLATE)
    runtime = read(RUNTIME)

    assert 'data-scope-filter="namespace"' in source
    assert 'data-scope-filter="period"' in source
    assert source.count('flex min-h-5 items-center justify-between gap-2') >= 2
    assert 'id="period-mode-label"' in source
    assert "periodModeLabel.textContent = isInventoryReport ? 'Snapshot' : 'Time Range'" in runtime
    assert 'data-generate-scope-tip="true"' in source
    assert 'Scope Contract' in source
    for copy in (
        'One cluster; optionally narrow by namespace.',
        'One registered storage system; no cluster or namespace scope.',
        'One active registry; committed KAORI evidence only.',
    ):
        assert copy in source
        assert copy in runtime
    assert 'All Namespaces' in runtime
    assert 'Select a cluster before queueing.' not in source + runtime
    assert 'id="cluster-guard"' not in source
    assert "const clusterGuard = document.getElementById('cluster-guard')" not in runtime
    assert 'setElementVisibility(clusterGuard, shouldBlockCluster)' not in runtime


def test_generate_report_uses_numbered_workflow_hierarchy_with_guided_stepper() -> None:
    source = read(TEMPLATE)

    expected = {
        'report-contract': '01',
        'infrastructure-scope': '02',
        'artifact': '03',
        'report-content': '04',
        'review-queue': '05',
    }
    for section, number in expected.items():
        assert f'data-generate-section-header="{section}"' in source
        assert re.search(rf"workflow_number\(['\"]{number}['\"]\)", source)

    assert 'data-generate-wizard-navigation="true"' in source
    assert 'data-wizard-step-state="{{ step_number }}"' in source
    assert 'data-selected-report-summary="true"' in source
    assert re.search(r"context_icon_marker\(['\"]file-check-2['\"]\)", source)
    assert 'data-generate-context-marker="{{ icon_name }}"' in source
    assert 'Selected Report Contract' in source
    assert 'data-report-builder-progress="true"' not in source
    macro = source.split('{% macro workflow_number', 1)[1].split('{%- endmacro %}', 1)[0]
    assert 'rounded-lg' in macro
    assert 'rounded-full' not in macro


def test_wizard_navigation_does_not_persist_until_final_step() -> None:
    source = read(TEMPLATE)
    runtime = read(RUNTIME)

    assert 'id="generate-report-form"' in source
    assert 'method="POST"' in source
    assert 'id="wizard-next-button"' in source
    assert 'id="wizard-back-button"' in source
    assert source.count('type="submit"') == 1
    assert "generateForm.addEventListener('submit'" in runtime
    assert 'if (currentWizardStep !== 5)' in runtime
    assert 'event.preventDefault()' in runtime
    assert 'highestVisitedWizardStep = Math.max' in runtime
    assert 'Nothing has been saved yet.' in runtime


def test_every_wizard_section_explains_its_operational_contract() -> None:
    source = read(TEMPLATE)
    runtime = read(RUNTIME)

    for guidance in (
        'What This Step Controls',
        'Scope Contract',
        'Publication Readiness',
        'Content Contract',
        'What Happens Next',
    ):
        assert guidance in source

    assert 'The report type is the authoritative contract.' in source
    assert 'Retained Asset Identity' in source
    assert 'Queueing creates a governed report request first.' in source
    assert 'Only published sections are accepted; revalidated before queueing.' in source
    assert 'Ready artifacts follow retention policy.' in source
    assert 'description.textContent = section.description' in runtime


def test_generate_report_uses_shared_form_control_size_and_normal_value_weight() -> None:
    source = read(TEMPLATE)

    assert '{% import "components/form_field.html" as form_field %}' in source

    select_ids = (
        'report-type-select',
        'cluster-select',
        'namespace-select',
        'object-storage-system-select',
        'period-select',
        'output-format-select',
    )
    for control_id in select_ids:
        match = re.search(
            rf'<select[^>]*id="{re.escape(control_id)}"[^>]*class="([^"]+)"',
            source,
            re.DOTALL,
        )
        assert match, f'missing select class for {control_id}'
        assert match.group(1).strip() == '{{ form_field.select_classes() }}'

    report_name = re.search(
        r'<input[^>]*id="report-name-input"[^>]*class="([^"]+)"',
        source,
        re.DOTALL,
    )
    assert report_name
    assert report_name.group(1).strip() == '{{ form_field.input_classes() }}'

    assert 'id="report-type-select"\n                                            class="mt-1.5' not in source
    assert 'id="output-format-select"\n                                                    class="mt-2' not in source

    shared = read(Path('app/templates/components/form_field.html'))
    for token in ('h-10', 'min-h-10', 'box-border', 'py-0', 'text-sm', 'font-normal', 'leading-5'):
        assert token in shared
    assert '<option value="{{ option.value }}"' in source
    assert 'class="font-normal"' in source


def test_generate_report_bounded_callouts_use_shared_semantic_authority() -> None:
    source = read(TEMPLATE)
    baseline = json.loads(read(ROOT / 'docs' / 'architecture' / 'ui-style-debt-baseline.json'))
    relative = TEMPLATE.relative_to(ROOT).as_posix()

    bounded = source.split('{% if not payload.generation_allowed %}', 1)[1].split(
        '<section class="overflow-hidden rounded-2xl', 1
    )[0]

    assert "operational_callout.semantic_surface_classes('warning')" in bounded
    assert bounded.count("operational_callout.semantic_border_classes('warning')") == 2
    assert "operational_callout.semantic_surface_classes('critical')" in bounded
    assert bounded.count("operational_callout.semantic_border_classes('critical')") == 1

    assert 'border-status-critical-border' not in bounded
    assert bounded.count('border-status-warning-border') == 0

    assert 'role="status"' in bounded
    assert 'aria-label="Artifact storage unavailable"' in bounded
    assert 'Artifact Storage Needs Review' in bounded
    assert 'Open Storage' in bounded
    assert 'role="alert"' in bounded
    assert 'aria-label="Unable to create report request"' in bounded
    assert 'Unable to Create Report Request' in bounded

    assert relative not in baseline['files']


def test_generate_report_readiness_badges_use_shared_semantic_border_authority() -> None:
    source = read(TEMPLATE)
    runtime = read(RUNTIME)

    readiness = source.split('aria-label="Request readiness"', 1)[1].split('<div id="readiness-summary"', 1)[0]

    assert readiness.count("operational_callout.semantic_border_classes('normal')") == 3
    assert readiness.count("operational_callout.semantic_border_classes('warning')") == 3
    assert 'border-status-normal-border' not in readiness
    assert 'border-status-warning-border' not in readiness
    assert 'function setReadinessItemTone' in runtime
    assert 'function syncOverallReadiness' in runtime


def test_generate_report_readiness_uses_live_scope_selection_instead_of_bootstrap_counts() -> None:
    runtime = read(RUNTIME)
    service = read(SERVICE)

    assert 'function scopeSelectionIsReady()' in runtime
    assert 'return Boolean(objectStorageSystemSelect && objectStorageSystemSelect.value)' in runtime
    assert 'if (reportType && reportType.requires_cluster === false)' in runtime
    assert 'return Boolean(clusterSelect && clusterSelect.value)' in runtime
    assert 'return hasRegisteredClusters && Boolean(clusterSelect.value)' not in runtime
    assert (
        'hasObjectStorageSystems && Boolean(objectStorageSystemSelect && objectStorageSystemSelect.value)'
        not in runtime
    )
    assert "if not bool(report_context.get('requires_cluster', True)):" in service


def test_generate_report_final_submit_is_backend_authoritative() -> None:
    runtime = read(RUNTIME)

    assert 'generateButton.disabled = false' in runtime
    assert 'create_report_request()/validate_form_state() is authoritative' in runtime
    assert 'if (!overallRequestReady) {\n                event.preventDefault()' not in runtime


def test_generate_report_review_recomputes_live_readiness_state() -> None:
    runtime = read(RUNTIME)

    show_step = runtime[runtime.index('function showWizardStep') : runtime.index('function validateWizardStep')]
    assert 'if (nextStep === 5) {' in show_step
    assert show_step.index('syncClusterGuard()') < show_step.index('currentWizardStep = nextStep')
    assert 'if (currentWizardStep === 5) {' not in show_step
    assert "clusterSelect.addEventListener('input', syncClusterSelection)" in runtime
    assert "clusterSelect.addEventListener('change', syncClusterSelection)" in runtime

    update_section = runtime[
        runtime.index('function updateSelectedSectionFromCheckbox') : runtime.index('function syncSectionCount')
    ]
    assert 'syncClusterGuard()' in update_section


def test_generate_report_runtime_updates_lucide_svg_classes_safely() -> None:
    runtime = read(RUNTIME)

    # Lucide replaces <i> nodes with <svg>; Firefox exposes SVGElement.className
    # as an SVGAnimatedString, so direct assignment throws a getter-only error.
    assert 'statusIcon.className =' not in runtime
    assert 'readinessOverallIcon.className =' not in runtime
    assert 'readinessSummaryIcon.className =' not in runtime
    assert 'previewEligibilityIcon.className =' not in runtime
    assert 'syncReadinessGlyph(statusIcon, isReady)' in runtime
    assert 'syncReadinessGlyph(readinessSummaryIcon, isReady)' in runtime


def test_wizard_footer_actions_compose_shared_button_variants_and_keep_js_visibility() -> None:
    from jinja2 import Environment

    template = read(TEMPLATE)
    runtime = read(RUNTIME)
    Environment().parse(template)
    assert '{% import "components/action_button.html" as action_button %}' in template
    footer = template.split('<footer class="flex flex-col gap-3 border-t', 1)[1].split('</footer>', 1)[0]
    assert "action_button.classes('secondary')" in footer
    assert footer.count("action_button.classes('secondary')") == 2
    assert footer.count("action_button.classes('primary')") == 2
    assert 'class="hidden {{ action_button.classes(' in footer
    for marker in (
        'wizard-back-button',
        'wizard-next-button',
        'generate-report-button',
        'data-operation-submit',
        'data-loading-label="Queueing report..."',
        'initial_request_ready',
        'disabled',
    ):
        assert marker in footer
    for token in (
        "wizardBackButton.classList.toggle('hidden'",
        "wizardBackButton.classList.toggle('inline-flex'",
        "wizardNextButton.classList.toggle('hidden'",
        "wizardNextButton.classList.toggle('inline-flex'",
        "generateButton.classList.toggle('hidden'",
        "generateButton.classList.toggle('inline-flex'",
    ):
        assert token in runtime
    assert 'min-h-9 items-center justify-center' not in footer


def test_generate_wizard_visual_refinement_keeps_initial_and_runtime_geometry_aligned() -> None:
    from jinja2 import Environment

    source = read(TEMPLATE)
    runtime = read(RUNTIME)
    Environment().parse(source)

    assert "table_label.count_text(wizard_steps|length, 'Step')" in source
    assert source.count("info_tip.render('generate-report-wizard-guide'") == 1
    assert 'sm:grid-cols-2 lg:grid-cols-5' in source
    assert 'flex h-full min-h-14 w-full items-center' in source
    assert 'flex h-full min-h-14 w-full items-center' in runtime
    assert 'grid items-start gap-5 lg:grid-cols-3' not in source
    assert 'self-start overflow-hidden rounded-xl border border-outline-subtle' not in source
    assert source.count('min-w-0 bg-surface-card p-4 lg:col-span-4') == 3
    assert 'Format reference only; the selected contract determines which formats are available.' in source
    assert 'sm:grid-cols-2 xl:grid-cols-3' in runtime
    assert "payload.selected_report_type.family == 'inventory' %}xl:grid-cols-3" in source
    for classes in (
        'flex min-w-0 items-start gap-3 rounded-lg border border-outline-subtle bg-surface-subtle p-4',
        'focus-within:ring-1 focus-within:ring-kaori-primary/30',
        'border-t border-outline-subtle pt-3 text-xs leading-5',
    ):
        assert classes in source
        assert classes in runtime
    summary = source.split('data-report-request-summary="true"', 1)[1].split(
        'aria-label="Request readiness"', 1
    )[0]
    assert 'truncate' not in summary
    for icon in ('file-text', 'crosshair', 'file-check-2', 'list-checks'):
        assert f'context_icon_marker("{icon}")' in summary
    assert '<span aria-hidden="true"> · </span>' in summary
    assert 'role="status"' in source.split('id="readiness-summary"', 1)[1].split('</div>', 1)[0]


def test_generate_review_guidance_and_readiness_glyphs_survive_runtime_updates() -> None:
    from jinja2 import Environment

    source = read(TEMPLATE)
    runtime = read(RUNTIME)
    Environment().parse(source)

    assert 'Derived from the selected report type.' in source
    assert 'Asset and period boundaries.' in source
    assert 'Asynchronous report lifecycle.' in source
    for title in ('Save Request', 'Dispatch Generation', 'Track Lifecycle', 'Govern Retention'):
        assert title in source
    assert '<ul id="preview-included-sections"' in source
    assert 'for section in payload.selected_section_options' in source
    assert 'previewIncludedSections.replaceChildren(' in runtime
    assert "document.createElement('li')" in runtime
    assert 'name.textContent = label' in runtime
    assert 'previewIncludedSections.textContent =' not in runtime
    assert 'data-readiness-glyph="normal"' in source
    assert 'data-readiness-glyph="warning"' in source
    assert '<span id="preview-eligibility-icon"' in source
    assert '<span id="readiness-summary-icon"' in source
    assert source.count('<span data-readiness-status-icon') == 2
    for marker in ('statusIcon', 'readinessSummaryIcon', 'previewEligibilityIcon'):
        assert f'syncReadinessGlyph({marker}, isReady)' in runtime
        assert f"{marker}.setAttribute('data-lucide'" not in runtime
    assert "glyph.classList.toggle('hidden', glyph.dataset.readinessGlyph" in runtime


def test_generate_composition_uses_full_width_contracts_and_review() -> None:
    source = read(TEMPLATE)
    runtime = read(RUNTIME)
    for step in (1, 2, 5):
        panel = source.split(f'data-wizard-panel="{step}">', 1)[1].split(
            '</section>', 1
        )[0]
        assert 'mt-5 space-y-4' in panel
        assert 'self-start' not in panel
        assert 'grid items-start gap-5 lg:grid-cols-3' not in panel
    assert 'grid items-start gap-4 md:grid-cols-2' in source
    assert 'lg:col-span-2' in source
    assert 'md:col-span-3' in source
    assert 'sm:grid-cols-2 xl:grid-cols-4' in source
    assert 'Only published sections are accepted; revalidated before queueing.' in source
    assert 'list-disc' not in source.split('id="preview-included-sections"', 1)[1].split('</ul>', 1)[0]
    assert "table_label.metadata_label(section.label, icon='check', wrap=true)" in source
    assert "item.className = 'min-w-0 max-w-full'" in runtime


def test_generate_aligns_contract_inputs_and_wraps_read_only_section_checklist() -> None:
    from jinja2 import Environment

    source = read(TEMPLATE)
    runtime = read(RUNTIME)
    Environment().parse(source)
    step = source.split('data-wizard-panel="1">', 1)[1].split('</section>', 1)[0]
    label_row = 'flex min-h-6 items-center gap-2 text-sm font-semibold text-content-primary'
    assert step.count(label_row) == 2
    assert 'All Namespaces covers the cluster; options use committed inventory.' in source
    checklist = source.split('id="preview-included-sections"', 1)[1].split('</ul>', 1)[0]
    assert 'role="list"' in checklist
    assert 'flex flex-wrap items-start gap-2' in checklist
    assert 'grid-cols-' not in checklist
    assert 'rounded-md border' not in checklist
    assert "table_label.metadata_label(section.label, icon='check', wrap=true)" in checklist
    assert '<template data-preview-section-label-template>' in source
    assert "table_label.metadata_label('', icon='check', wrap=true)" in source
    assert "documentRoot.querySelector('[data-preview-section-label-template]')" in runtime
    assert 'previewSectionLabelTemplate.content.cloneNode(true)' in runtime
    assert "content.querySelector('.kaori-semantic-label > span')" in runtime
    assert 'if (selectedLabels.length && previewSectionLabelTemplate)' in runtime
    assert 'name.textContent = label' in runtime
    assert 'Track status in Generated Reports.' in source
    assert 'Ready artifacts follow retention policy.' in source
    assert 'No sections selected.' in checklist
    assert 'No sections selected.' in runtime
