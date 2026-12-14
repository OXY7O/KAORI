from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

FORM_CONTEXT_CONSUMERS = (
    'app/templates/kubernetes/operations/configmaps/create.html',
    'app/templates/kubernetes/operations/configmaps/update.html',
    'app/templates/kubernetes/operations/configmaps/delete.html',
    'app/templates/kubernetes/operations/secrets/create.html',
    'app/templates/kubernetes/operations/secrets/replace.html',
    'app/templates/kubernetes/operations/secrets/delete.html',
    'app/templates/kubernetes/operations/secrets/reveal.html',
)


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_shared_form_with_context_component_owns_canonical_geometry() -> None:
    source = read('app/templates/components/form_with_context_rail.html')
    assert 'grid gap-6 xl:grid-cols-12 xl:items-start' in source
    assert 'min-w-0 xl:col-span-8' in source
    assert 'min-w-0 space-y-4 xl:col-span-4 xl:sticky xl:top-5' in source


def test_reviewed_operations_tasks_consume_shared_form_with_context_geometry() -> None:
    for relative in FORM_CONTEXT_CONSUMERS:
        source = read(relative)
        assert 'components/form_with_context_rail.html' in source
        assert 'form_context.layout_classes()' in source
        assert 'form_context.main_classes()' in source
        assert 'form_context.rail_classes()' in source
        assert 'components/info_flow.html' in source
        assert 'components/information_guide_card.html' in source
        assert 'class="grid gap-6 xl:grid-cols-12 xl:items-start"' not in source


def test_integration_registration_pages_remain_visual_references_until_refactor() -> None:
    references = (
        'app/templates/kubernetes/cluster/add.html',
        'app/templates/integrations/observability/metrics_source/instance_form.html',
        'app/templates/integrations/observability/alert_source/providers/alertmanager/instance_form.html',
    )
    for relative in references:
        source = read(relative)
        assert 'xl:grid-cols-12 xl:items-start' in source
        assert 'xl:col-span-8' in source
        assert 'space-y-4 xl:col-span-4 xl:sticky xl:top-5' in source


def test_form_with_context_standard_is_indexed_and_distinct_from_fixed_width_rail() -> None:
    standard = read('docs/design/components/FORM_WITH_CONTEXT_RAIL.md')
    right_rail = read('docs/design/components/RIGHT_CONTEXT_RAIL.md')
    design_readme = read('docs/design/README.md')
    assert '# KAORI Form + Right Context Standard' in standard
    assert 'Register Kubernetes Connection' in standard
    assert 'Register Metrics Source' in standard
    assert 'Register Alertmanager Connection' in standard
    assert 'Create Kubernetes ConfigMap' in standard
    assert 'Protected Kubernetes Secret Reveal' in standard
    assert 'FORM_WITH_CONTEXT_RAIL.md' in right_rail
    assert 'components/FORM_WITH_CONTEXT_RAIL.md' in design_readme


def test_shared_form_field_alignment_contract_is_owned_by_contract_tests() -> None:
    field = read('app/templates/components/form_field.html')
    standard = read('docs/design/components/FORM_FIELD.md')
    form_standard = read('docs/design/components/FORM.md')

    for token in (
        'macro label_row',
        'min-h-6',
        'macro select_classes',
        'mt-2 box-border h-10 min-h-10 w-full',
        'macro help',
    ):
        assert token in field
    for token in (
        '# KAORI Form Field Alignment Standard',
        'Helper / Validation Copy',
        'never between label and control',
        'do not mix `h-10` and `h-11`',
    ):
        assert token in standard
    assert 'Form + Right Context' in form_standard


def test_form_with_context_contract_runs_from_canonical_contract_gate() -> None:
    quality_gate = read('scripts/quality_gate.sh')
    assert 'run_contract_migration_gate' in quality_gate
    assert "'Contract & Migration Safety'" in quality_gate
    assert 'tests/contracts' in quality_gate
    assert 'tests/migrations' in quality_gate
    assert 'run_pytest_capture' in quality_gate
    assert 'verify_form_with_context_standard.py' not in quality_gate


def test_balanced_compact_form_stretches_outer_columns_without_stretching_rail_cards() -> None:
    from jinja2 import Environment

    component = (
        Environment(autoescape=True).from_string(read('app/templates/components/form_with_context_rail.html')).module
    )
    assert str(component.layout_classes()).strip() == 'grid gap-6 xl:grid-cols-12 xl:items-start'
    assert str(component.balanced_layout_classes()).strip() == 'grid gap-6 xl:grid-cols-12 xl:items-stretch'
    assert str(component.balanced_main_classes()).strip() == 'flex min-w-0 flex-col xl:col-span-8'
    assert str(component.balanced_rail_classes()).strip() == (
        'flex min-w-0 flex-col gap-4 xl:col-span-4 xl:justify-between'
    )
    host = read('app/templates/infrastructure_automation/host_enrollment.html')
    assert 'form_context.balanced_layout_classes() if balanced else form_context.layout_classes()' in host
    assert 'form_context.balanced_main_classes() if balanced else form_context.main_classes()' in host
    assert 'form_context.balanced_rail_classes() if balanced else form_context.rail_classes()' in host
    assert 'not error and not form.errors' in host
