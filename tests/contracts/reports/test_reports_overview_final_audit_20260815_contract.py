import ast
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def has_python_string(source: str, expected: str) -> bool:
    return any(
        isinstance(node, ast.Constant) and isinstance(node.value, str) and expected in node.value
        for node in ast.walk(ast.parse(source))
    )


def test_reports_overview_identity_and_hero_copy_are_explicit() -> None:
    service = read('app/reports/overview/service.py')
    presentation = read('app/reports/overview/presentation.py')
    page = read('app/templates/reports/overview/index.html')

    assert "'page_title': 'Reports Overview'" in service
    assert "normalized.setdefault('page_title', 'Reports Overview')" in presentation
    assert '{% block title %}Reports Overview{% endblock title %}' in page
    assert 'Review reporting readiness, artifacts, automation, and coverage.' in service


def test_report_workspace_hero_descriptions_keep_consistent_operational_depth() -> None:
    files = {
        'overview': read('app/reports/overview/service.py'),
        'generate': read('app/reports/generate/service.py'),
        'generated': read('app/templates/reports/generated/index.html'),
        'generated_detail': read('app/templates/reports/generated/detail.html'),
        'templates': read('app/reports/report_templates/service.py'),
        'schedules': read('app/reports/schedules/service.py'),
        'storage': read('app/reports/storage/service.py'),
    }

    expected_fragments = {
        'overview': 'Review reporting readiness, artifacts, automation, and coverage.',
        'generate': 'Build governed reports from approved Analytics or Inventory data.',
        'generated': 'Review report execution, artifacts, storage, and lifecycle state.',
        'generated_detail': 'Review report scope, artifacts, execution, and delivery readiness.',
        'templates': 'Manage report templates for Analytics and Inventory output formats.',
        'schedules': 'Automate Analytics and Inventory reports with governed schedules.',
        'storage': 'Review report storage readiness, integrity, and artifact lifecycle.',
    }
    for key, fragment in expected_fragments.items():
        if key in {'templates', 'storage'}:
            assert has_python_string(files[key], fragment)
        else:
            assert fragment in files[key]


def test_reports_overview_uses_operational_reading_and_contract_boundary_not_generic_tips() -> None:
    posture = read('app/templates/reports/overview/partials/_reporting_operational_posture.html')
    estate = read('app/templates/reports/overview/partials/_reporting_estate_capability.html')
    contracts = read('app/templates/reports/overview/partials/_reporting_contracts_automation.html')

    assert 'Operational Reading' in posture
    assert 'Performance Tip' not in posture
    assert 'Completion Rate measures resolved requests only' in posture
    assert 'Reporting Domain Coverage' in estate
    assert 'Contracts &amp; Automation' in contracts
    assert 'Retained Artifact Mix' in estate
    assert 'Published Contract Families' in contracts
    assert 'Automation Boundary' in contracts
    assert 'Output Contract' in estate
    assert 'Format Tip' not in estate
    assert 'Published formats stay family-owned' in estate
    assert 'Published contracts are admitted to Generate' in contracts
    assert 'Analytics Reports' in estate and 'PDF · XLSX · CSV' in estate
    assert 'Inventory Reports' in estate and 'XLSX · CSV' in estate
    assert 'Candidate Domains' in estate and 'Contract + renderer required' in estate
    assert 'text-[' not in estate
    assert 'text-[' not in contracts


def test_planned_report_coverage_is_definition_owned_not_embedded_in_overview_service() -> None:
    service = read('app/reports/overview/service.py')
    catalog = read('app/reports/catalog.py')
    definitions = read('app/definitions/report_coverage.py')
    document = yaml.safe_load(read('app/definitions/catalogs/reports/coverage.yaml'))

    assert document['schema_version'] == 1
    assert document['kind'] == 'report_coverage_catalog'
    assert {item['key'] for item in document['domains']} == {'object_storage', 'server', 'hci', 'secrets_pki'}
    object_storage = next(item for item in document['domains'] if item['key'] == 'object_storage')
    assert object_storage['status'] == 'Published'
    assert object_storage['tone'] == 'normal'
    assert len(object_storage['items']) == 3
    assert 'SERVER_REPORT_TYPE_COVERAGE' not in service
    assert 'HCI_REPORT_TYPE_COVERAGE' not in service
    assert 'REPORT_COVERAGE_DOMAINS' in service
    assert "load_definition_document('reports/coverage.yaml'" in definitions
    assert 'REPORT_COVERAGE_DOMAINS as REPORT_COVERAGE_DOMAINS' in catalog
    assert "load_definition_document('reports/coverage.yaml'" not in catalog


def test_reports_overview_surfaces_object_storage_without_overclaiming_generate_support() -> None:
    service = read('app/reports/overview/service.py')
    estate = read('app/templates/reports/overview/partials/_reporting_estate_capability.html')
    coverage = yaml.safe_load(read('app/definitions/catalogs/reports/coverage.yaml'))

    object_storage = next(item for item in coverage['domains'] if item['key'] == 'object_storage')
    assert object_storage['status'] == 'Published'
    assert object_storage['description'] == (
        'Published object storage contracts; evidence-ready analytics candidates.'
    )
    assert 'Object Storage Inventory Report' not in {item['name'] for item in object_storage['items']}
    assert 'Object Storage Forecast Report' in {item['name'] for item in object_storage['items']}
    assert "'status': 'Published'" in service
    assert "'published_count': len(published_items)" in service
    assert 'Reporting Domain Coverage' in estate
    assert 'Only Published contracts are selectable in Generate.' in estate
    assert 'Published = registered contract + renderer; candidates cannot run.' in estate


def test_reports_overview_does_not_execute_legacy_unrendered_context_builders() -> None:
    service = read('app/reports/overview/service.py')
    payload_body = service.split('def get_reports_overview_payload()', 1)[1].split(
        '\n\ndef get_report_architecture_context', 1
    )[0]

    assert 'get_notification_delivery_context()' not in payload_body
    assert 'get_pipeline_status(' not in payload_body
    assert 'get_current_status(' not in payload_body
    assert 'get_reporting_context(' not in payload_body
    assert 'get_reporting_operating_model(' not in payload_body
    assert 'get_data_collection_status(' not in payload_body
    assert "'report_type_coverage': report_type_coverage" in payload_body
    assert "'reporting_operations': get_reporting_operations" in payload_body
