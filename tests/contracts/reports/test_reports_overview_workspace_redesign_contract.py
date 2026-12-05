from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OVERVIEW = ROOT / 'app' / 'templates' / 'reports' / 'overview'
SERVICE = ROOT / 'app' / 'reports' / 'overview' / 'service.py'
PRESENTATION = ROOT / 'app' / 'reports' / 'overview' / 'presentation.py'


def read(path: Path) -> str:
    return path.read_text()


def test_reports_overview_uses_canonical_hero_and_separate_governed_sections() -> None:
    source = read(OVERVIEW / 'index.html')

    assert 'data-reports-overview-layout="operational-full-width"' in source
    assert "page_hero.intro('file-text', 'Reports', 'file-text')" in source
    assert '<h1 class="{{ page_hero.title_classes() }}">Overview</h1>' in source
    assert 'Reports Overview' in source
    assert 'page_hero.shell_classes()' in source
    assert 'page_hero.layout_classes()' in source
    assert 'page_hero.content_classes()' in source
    assert 'page_hero.context_card(' in source
    assert 'data-reports-hero-layout="canonical-7-5"' in source

    assert '_reporting_operational_posture.html' in source
    assert '_reporting_estate_capability.html' in source
    assert '_reporting_contracts_automation.html' in source
    assert '{% import "components/framed_workspace_tabs.html" as framed_workspace_tabs %}' in source
    assert 'id="reports-overview-workspace"' in source
    assert 'framed_workspace_tabs.render_navigation(reporting_tabs,' in source
    assert "hx_target='#reports-overview-workspace'" in source
    assert "hx_select='#reports-overview-workspace'" in source
    assert "hx_swap='outerHTML show:none'" in source
    assert 'Reporting Landscape' not in source
    assert 'Reporting Governance' not in source
    for legacy in (
        '_reporting_operations.html',
        '_reporting_statistics.html',
        '_reporting_portfolio.html',
        '_reporting_coverage.html',
        '_recent_reports.html',
    ):
        assert legacy not in source

    assert 'min-h-[13rem]' not in source
    assert 'xl:grid-cols-12' not in source


def test_reports_overview_hero_keeps_health_in_canonical_context_card() -> None:
    source = read(OVERVIEW / 'index.html')
    service = read(SERVICE)

    assert 'payload.selected_cluster_label' in source
    assert "'S3 Artifact Storage'" in source
    assert "' Reporting Domains'" in source
    assert 'payload.report_type_coverage.domain_count' in source
    assert "'Reporting Posture'" in source
    assert "'Artifact Readiness'" in source
    assert "('circle-check', 'Ready', ready_card.value, 'Available artifacts')" in source
    assert re.search(r"hero_action_label = ['\"]Open Storage['\"]", source)
    assert 'hero_status_label = payload.reporting_posture.label' in source
    assert "return {'label': 'Degraded', 'tone': 'warning', 'reason': 'storage'}" in service
    assert "return {'label': 'Degraded', 'tone': 'warning', 'reason': 'queue'}" in service

    for label in ('Generated', 'Ready', 'In Progress', 'Failed'):
        assert f"'label': '{label}'" in service


def test_operational_posture_merges_runtime_and_generation_statistics() -> None:
    source = read(OVERVIEW / 'partials' / '_reporting_operational_posture.html')
    service = read(SERVICE)
    presentation = read(PRESENTATION)

    assert '{% import "components/table_label.html" as table_label %}' in source
    assert 'data-reports-overview-block="operational-posture"' in source
    assert 'Reporting Operational Posture' in source
    assert 'Runtime Health' in source
    assert 'Generation Performance' in source
    assert 'payload.reporting_operations' in source
    assert 'payload.artifact_statistics[:2]' in source
    assert 'data-reporting-performance-reading="true"' in source
    assert 'Operational Reading' in source
    assert 'Completion Rate measures resolved requests only' in source
    assert 'table_label.status_indicator_label' in source

    for label in ('Generation Queue', 'Active Schedules', 'Artifact Storage'):
        assert label in service
    for label in ('Requests This Month', 'Completion Rate'):
        assert label in service
        assert label in presentation

    assert 'data-report-storage-incident="overview"' in source
    assert 'S3 Artifact Storage Disconnected' in source
    assert 'Verify Now' in source


def test_estate_and_contracts_are_distinct_source_owned_cards() -> None:
    source = read(OVERVIEW / 'partials' / '_reporting_estate_capability.html')
    contracts = read(OVERVIEW / 'partials' / '_reporting_contracts_automation.html')
    service = read(SERVICE)
    presentation = read(PRESENTATION)

    assert 'data-reports-overview-block="contracts-automation"' in contracts
    assert 'aria-labelledby="contracts-automation-title"' in contracts
    assert 'data-reports-overview-block="estate-capability"' in source
    assert 'Reporting Domain Coverage' in source
    assert 'Artifact Estate' in source
    assert 'Contracts &amp; Automation' in contracts
    assert 'payload.report_type_coverage.domains' in source
    assert 'data-report-domain-coverage="true"' in source
    assert 'Publication Boundary' in source
    assert 'Published = registered contract + renderer; candidates cannot run.' in source
    assert 'payload.summary_cards[0]' in source
    assert 'payload.artifact_statistics[2]' in source
    assert 'data-artifact-estate-snapshot="true"' in source
    assert 'Retained Artifacts' in source
    assert 'data-artifact-estate-distribution="true"' in source
    assert 'payload.artifact_portfolio.families' in source
    assert 'Retained Artifact Mix' in source
    assert 'data-artifact-family-tip' not in source
    assert 'payload.artifact_portfolio.formats' in source
    assert 'data-output-contract="true"' in source
    assert 'Output Contract' in source
    assert 'Analytics Reports' in source
    assert 'PDF · XLSX · CSV' in source
    assert 'Inventory Reports' in source
    assert 'XLSX · CSV' in source
    assert 'Candidate Domains' in source
    assert 'Contract + renderer required' in source
    assert 'Contracts &amp; Automation' in contracts
    assert 'payload.automation_summary.active_schedules' in contracts
    assert 'payload.reporting_coverage' in contracts
    assert 'data-contract-family-summary="true"' in contracts
    assert 'Published Contract Families' in contracts
    assert 'data-contract-automation-boundary="true"' in contracts
    assert 'Automation Boundary' in contracts
    assert 'group.contract_count' in contracts
    assert 'Generated Reports' in source
    assert 'Templates' in source
    assert "url_for('reports.report_templates')" in source
    assert "url_for('reports.templates')" not in source
    assert 'text-[' not in source

    for label in ('Artifact Footprint', 'Custom Templates'):
        assert label in service
        assert label in presentation
    assert 'def get_artifact_portfolio()' in service
    assert 'def get_automation_summary(' in service
    assert "group['contract_count'] = len(group['items'])" in service


def test_estate_visual_density_reuses_evidence_tiles_and_preserves_readability() -> None:
    source = read(OVERVIEW / 'partials' / '_reporting_estate_capability.html')

    assert '{% import "components/operational_evidence_tile.html" as evidence_tile %}' in source
    assert 'sm:line-clamp-2 sm:min-h-10' not in source
    assert 'title="{{ domain.description }}"' in source
    assert 'xl:whitespace-nowrap' not in source
    assert 'Published = registered contract + renderer; candidates cannot run.' in source
    assert 'data-artifact-family-tiles="true"' in source
    assert 'data-artifact-format-tiles="true"' in source
    assert 'evidence_tile.snapshot(item.label, item.value, item.icon, none, compact=true)' in source
    assert "evidence_tile.snapshot(item.label, item.value, 'file-stack', none, compact=true)" in source
    assert 'mt-auto pt-4' not in source
    assert 'Ready or archived artifacts.' in source
    assert 'Ready or archived artifacts retained in the reporting estate.' not in source
    assert 'Contracts &amp; Automation' not in source
    catalog = read(ROOT / 'app/definitions/catalogs/reports/coverage.yaml')
    assert (
        'Planned only. No Vault Secret export or report execution without approved scope, committed data, and safety.'
        in catalog
    )


def test_overview_removes_floating_heading_icons_without_losing_operational_icons() -> None:
    estate = read(OVERVIEW / 'partials' / '_reporting_estate_capability.html')
    contracts = read(OVERVIEW / 'partials' / '_reporting_contracts_automation.html')

    # Trailing icons in section headers are decorative and disconnect from the text.
    for icon in ('network', 'archive', 'layers-2', 'file-stack'):
        assert f'<i data-lucide="{icon}"' not in estate
    assert '<i data-lucide="folder-tree"' not in contracts

    # Preserve icons that communicate report-domain identity or metric meaning.
    assert 'data-lucide="{{ domain.icon }}"' in estate
    assert 'evidence_tile.snapshot(item.label, item.value, item.icon, none, compact=true)' in estate
    assert 'data-lucide="{{ group.icon }}"' in contracts


def test_overview_is_not_an_artifact_registry_or_configuration_page() -> None:
    combined = '\n'.join(
        read(path)
        for path in (
            OVERVIEW / 'index.html',
            OVERVIEW / 'partials' / '_reporting_operational_posture.html',
            OVERVIEW / 'partials' / '_reporting_estate_capability.html',
            OVERVIEW / 'partials' / '_reporting_contracts_automation.html',
        )
    )

    for forbidden in (
        'Access Key',
        'Secret Key',
        'Bucket Prefix',
        'Retention Days',
        'Cron Expression',
        'Storage Path',
        'Recent Generated Reports',
        'Reporting Statistics',
        'Reporting Portfolio',
        'Reporting Capability',
    ):
        assert forbidden not in combined


def test_overview_compact_metadata_and_automation_values_have_one_owner() -> None:
    from jinja2 import Environment

    partials = OVERVIEW / 'partials'
    posture = read(partials / '_reporting_operational_posture.html')
    estate = read(partials / '_reporting_estate_capability.html')
    contracts = read(partials / '_reporting_contracts_automation.html')
    component = read(ROOT / 'app/templates/components/operational_evidence_tile.html')

    for source, guide in (
        (estate, 'reporting-estate-capability-guide'),
        (estate, 'reporting-artifact-estate-guide'),
        (contracts, 'reporting-contracts-automation-guide'),
    ):
        Environment().parse(source)
        assert source.count(f"info_tip.render('{guide}'") == 1
        assert 'table_label.count_text(' in source
    Environment().parse(posture)
    assert 'reporting-operational-posture-guide' not in posture
    assert 'info_tip.render(' not in posture
    assert 'table_label.count_text(' in posture
    Environment().parse(component)
    assert 'macro snapshot(label, value, icon, role, compact=false)' in component
    assert '{% if compact %}' in component
    assert 'data-reporting-automation-indicators="full-width"' in contracts
    assert 'md:grid-cols-2' in contracts
    for value in ('available_contracts', 'active_schedules', 'total_schedules', 'custom_templates'):
        assert contracts.count(f'payload.automation_summary.{value}') == 1
    assert "'Retained family'" not in estate
    assert "'Output format'" not in estate


def test_reporting_landscape_has_independent_scalable_domain_and_artifact_cards() -> None:
    source = read(OVERVIEW / 'partials' / '_reporting_estate_capability.html')
    coverage, estate = source.split('aria-labelledby="artifact-estate-title"', 1)
    assert 'data-reports-overview-block="domain-coverage"' in coverage
    assert 'data-reports-overview-block="estate-capability"' in estate
    assert 'sm:grid-cols-2 sm:px-6 xl:grid-cols-3' in coverage
    assert 'for domain in payload.report_type_coverage.domains' in coverage
    assert 'for item in domain.items' not in coverage
    assert 'domain.published_count' in coverage
    assert 'domain.candidate_count' in coverage
    assert 'domain.description' in coverage
    assert 'table_label.status_indicator_label(domain.status' in coverage
    assert 'lg:grid-cols-2 lg:divide-x' not in source
    assert 'data-artifact-estate-snapshot' not in coverage
    assert 'data-artifact-estate-snapshot' in estate
    assert 'text-base font-semibold leading-6 text-content-primary">Artifact Estate</h2>' in estate
    assert 'data-report-domain-coverage' not in estate
    assert 'data-output-contract' in estate


def test_reports_overview_renders_only_the_selected_framed_workspace() -> None:
    from jinja2 import Environment, FileSystemLoader

    source = read(OVERVIEW / 'index.html')
    tab_setup = source.split('{% set reporting_tabs =', 1)[1].split('    <div class="space-y-6"', 1)[0]
    workspace = source.split('        <section id="reports-overview-workspace"', 1)[1]
    workspace = (
        '<section id="reports-overview-workspace"'
        + workspace.split('    </div>\n{% endblock dashboard_content %}', 1)[0]
    )

    def url_for(endpoint: str, **values: str) -> str:
        return f'/reports/?tab={values["tab"]}' if endpoint == 'reports.overview' else '/reports/destination'

    class User:
        def has_permission(self, _permission: str) -> bool:
            return False

    # Render the actual tab setup, shared navigation and all selected partials.
    # Use a deterministic payload with no database or provider dependency.
    env = Environment(
        loader=FileSystemLoader(ROOT / 'app/templates'),
        autoescape=True,
    )
    # The shared table module also declares unrelated environment-label macros.
    env.filters['environment_name'] = lambda value, empty='': value or empty
    env.globals.update(url_for=url_for, current_user=User())
    template = env.from_string(
        '{% import "components/framed_workspace_tabs.html" as framed_workspace_tabs %}'
        '{% import "components/table.html" as table_ui %}'
        '{% import "components/table_label.html" as table_label %}'
        '{% set reporting_tabs =' + tab_setup + workspace
    )
    for selected, block in (
        ('coverage', 'domain-coverage'),
        ('estate', 'estate-capability'),
        ('automation', 'contracts-automation'),
    ):
        rendered = template.render(
            selected_tab=selected,
            payload={
                'report_type_coverage': {'domains': []},
                'summary_cards': [{'value': 1}],
                'artifact_statistics': [{}, {}, {'label': 'Artifact Footprint', 'value': '0 B', 'caption': ''}],
                'artifact_portfolio': {'families': [], 'formats': []},
                'automation_summary': {
                    'available_contracts': 23,
                    'active_schedules': 0,
                    'total_schedules': 0,
                    'custom_templates': 0,
                },
                'reporting_coverage': [],
            },
        )
        assert rendered.count('data-reports-overview-workspace=') == 1
        assert f'data-reports-overview-workspace="{selected}"' in rendered
        assert rendered.count('data-reports-overview-block=') == 1
        assert f'data-reports-overview-block="{block}"' in rendered
        assert rendered.count('aria-current="page"') == 1
        for key in ('coverage', 'estate', 'automation'):
            assert f'href="/reports/?tab={key}"' in rendered
        assert 'hx-push-url="true"' in rendered
        assert 'hx-target="#reports-overview-workspace"' in rendered
        assert 'hx-select="#reports-overview-workspace"' in rendered
        for key, badge in (
            ('coverage', '0 Domains'),
            ('estate', '1 Retained'),
            ('automation', '23 Published'),
        ):
            assert re.search(
                rf'id="reports-overview-{key}-nav-badge"[^>]*>\s*{badge}\s*</span>',
                rendered,
            )
        if selected == 'estate':
            assert '1 Retained Artifact' in rendered
            assert 'Open guide: Artifact Estate' in rendered
            assert 'Open guide: Reporting Domain Coverage' not in rendered
        elif selected == 'coverage':
            assert 'Open guide: Reporting Domain Coverage' in rendered
            assert 'Open guide: Artifact Estate' not in rendered

    assert 'components/section_intro.html' in source
    assert source.index("section_intro.render('Reporting Workspace'") < source.index('id="reports-overview-workspace"')
    assert 'aria-labelledby="reporting-workspace-heading"' in source


def test_artifact_estate_refinement_uses_compact_kpis_and_balanced_distribution() -> None:
    from jinja2 import Environment

    source = read(OVERVIEW / 'partials' / '_reporting_estate_capability.html')
    Environment().parse(source)
    estate = source.split('aria-labelledby="artifact-estate-title"', 1)[1]
    snapshot = estate.split('data-artifact-estate-snapshot="true"', 1)[1].split(
        'data-artifact-estate-distribution="true"', 1
    )[0]
    assert 'for icon, label, value, caption in estate_indicators' in snapshot
    assert 'rounded-lg bg-kaori-soft text-kaori-primary' in snapshot
    assert snapshot.index('</div>') < snapshot.index('{{ value }}') < snapshot.index('{{ caption }}')
    assert 'xl:grid-cols-5' in estate
    assert re.search(r'xl:col-span-2"\s+aria-labelledby="retained-artifact-mix-title"', estate)
    assert re.search(r'xl:col-span-3"\s+aria-labelledby="artifact-output-formats-title"', estate)
    assert 'Retained artifacts by report family.' in estate
    assert 'Retained artifacts by file format.' in estate
    assert 'A retained record does not independently verify object existence' in estate
    assert 'data-output-contract="true"' in estate
    catalog = read(ROOT / 'app/definitions/catalogs/reports/coverage.yaml')
    assert 'Published object storage contracts; evidence-ready analytics candidates.' in catalog
    assert 'Two canonical Object Storage report contracts are published' not in catalog
