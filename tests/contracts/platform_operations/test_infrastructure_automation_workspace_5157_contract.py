"""#5157: read-only Infrastructure Automation workspace and canonical navigation."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import render_template

from app import create_app
from app.common.pagination import build_pagination_window, pagination_payload
from app.common.workspace_navigation import build_sidebar_navigation

ROOT = Path(__file__).resolve().parents[3]
PARTIAL = 'infrastructure_automation/_lifecycle_workspace.html'


def _principal():
    return SimpleNamespace(
        is_authenticated=True,
        has_permission=lambda permission: permission in {'integrations.manage', 'jobs.view'},
    )


def test_automation_workspace_is_an_operations_center_capability():
    app = create_app('testing')
    endpoints = {rule.endpoint: rule for rule in app.url_map.iter_rules()}
    endpoint = 'platform_operations.infrastructure_automation.index'
    assert endpoint in endpoints
    rule = endpoints[endpoint]
    assert rule.rule == '/platform-operations/infrastructure-automation/'
    assert 'GET' in rule.methods
    assert 'POST' not in rule.methods

    with app.test_request_context(rule.rule):
        sections = build_sidebar_navigation(endpoint, _principal())
    operations = next(item for section in sections for item in section['items'] if item['key'] == 'operations_center')
    assert operations['active']
    assert any(
        capability['key'] == 'infrastructure_automation' and capability['active']
        for capability in operations['children']
    )


def test_zero_connections_keep_navigation_and_hero_but_block_operational_content():
    app = create_app('testing')
    principal = _principal()
    with app.test_request_context('/platform-operations/infrastructure-automation/'):
        for tab, active_key in (
            ('overview', 'overview'),
            ('inventory', 'inventory'),
            ('profiles', 'profiles'),
            ('connections', 'profiles'),
            ('patching', 'patching'),
            ('lifecycle', 'plans'),
            ('executions', 'runs-evidence'),
            ('schedules', 'schedules'),
            ('compliance', 'compliance'),
        ):
            rendered = render_template(
                PARTIAL,
                active_tab=tab,
                total_connections=0,
                selected_connection_id=None,
                details=None,
                current_user=principal,
            )
            assert 'data-kaori-page-navigation-header' in rendered
            assert f'id="infrastructure-automation-nav-{active_key}"' in rendered
            assert 'aria-current="page"' in rendered
            assert 'Infrastructure Automation</h1>' in rendered
            assert rendered.count('data-kaori-blocked-state') == 1
            assert 'Connect Your First Automation Source' in rendered
            assert 'Setup Required' in rendered
            assert 'href="/integrations/ansible"' in rendered
            assert 'Choose Automation Profile' in rendered
            assert 'Register an automation source to access infrastructure automation workspaces.' in rendered
            assert 'Kubespray' not in rendered
            assert 'Kubernetes Lifecycle' not in rendered
            assert 'Not Admitted' in rendered
            for prohibited in (
                'Automation Estate',
                'Operational Oversight',
                'No Automation Executions',
                'data-kaori-automation-profiles',
                'data-kaori-automation-planned',
                'data-kaori-canonical-registry-filter',
                'data-kaori-canonical-registry-footer',
                'data-kaori-infrastructure-automation-detail',
                'Run Kubespray',
                '<form method="POST"',
            ):
                assert prohibited not in rendered


def test_domain_read_model_preserves_provider_boundary_and_execution_denial():
    workspace = (ROOT / 'app/infrastructure_automation/workspace.py').read_text()
    route = (ROOT / 'app/infrastructure_automation/routes.py').read_text()
    for prohibited in ('ansible_runner.run', 'subprocess.run(', 'requests.get(', '.apply_async('):
        assert prohibited not in workspace
        assert prohibited not in route
    assert 'integration_type=INTEGRATION_TYPE' in workspace
    assert 'integration_instance_id=selected.id' in workspace
    assert "asset_type='kubernetes_cluster'" in workspace
    assert "'execution_authorized': False" in workspace
    assert "@permission_required('integrations.manage')" in route
    assert '@bp.get(' in route
    assert '@bp.post(' not in route


def test_workspace_does_not_trust_unbounded_or_unqualified_input():
    from app.infrastructure_automation.workspace import _bounded_query

    assert _bounded_query('  kubespray  ') == 'kubespray'
    assert _bounded_query('a' * 150) == 'a' * 80


def test_provider_inventory_evidence_is_permission_scoped_and_non_executable():
    workspace = (ROOT / 'app/infrastructure_automation/workspace.py').read_text()
    projection = (ROOT / 'app/infrastructure_automation/kubernetes/inventory_receipt.py').read_text()
    template = (ROOT / 'app/templates/infrastructure_automation/_lifecycle_workspace.html').read_text()
    assert (
        "'inventory_store': committed_inventory_receipt_review(selected).presentation() if can_inventory else None"
        in workspace
    )
    receipt_template = (ROOT / 'app/templates/infrastructure_automation/_inventory_receipt_evidence.html').read_text()
    assert 'infrastructure_automation/_inventory_receipt_evidence.html' in template
    assert 'data-kaori-inventory-store-evidence' in receipt_template
    assert '{% if not details.can_inventory %}' in receipt_template
    assert 'Historical Source Aligned' in receipt_template
    assert 'Run Kubespray' not in template
    assert "'execution_authorized': False" not in projection or 'execution_authorized: bool = False' in projection
    for prohibited in ('requests.get(', 'ansible_runner.run', 'subprocess.run(', 'secret_id.data'):
        assert prohibited not in projection
    assert 'defer(OpenBaoInstance.secret_id)' in projection
    assert 'defer(VaultInstance.secret_id)' in projection


def test_remote_review_posture_is_jobs_permission_scoped_and_non_authorizing():
    workspace = (ROOT / 'app/infrastructure_automation/workspace.py').read_text()
    projection = (ROOT / 'app/infrastructure_automation/remote_review_posture.py').read_text()
    template = (ROOT / 'app/templates/infrastructure_automation/_lifecycle_workspace.html').read_text()
    assert (
        "'remote_review': committed_remote_review_posture(selected).presentation() if can_jobs else None" in workspace
    )
    assert '{% if details.can_jobs and details.remote_review %}' in template
    assert 'data-kaori-remote-review-evidence' in template
    assert 'Historical Review' in projection
    assert 'execution_authorized: bool = False' in projection
    assert '.order_by(JobExecution.created_at.desc(),JobExecution.id.desc()).first()' in ''.join(projection.split())
    for prohibited in (
        'ansible_runner.run',
        '.apply_async(',
        'review_remote_preflight_target(',
        'resolve_remote_worker_review(',
    ):
        assert prohibited not in projection


def test_filtered_connections_are_not_initial_setup():
    app = create_app('testing')
    with app.test_request_context('/platform-operations/infrastructure-automation/?q=missing'):
        rendered = render_template(
            PARTIAL,
            active_tab='connections',
            connections=[],
            pagination=pagination_payload(build_pagination_window(total_items=0)),
            selected_query='missing',
            selected_connection_id=None,
            total_connections=2,
            details=None,
            can_jobs=False,
            can_inventory=False,
        )
    assert 'No Matching Connections' in rendered
    assert 'data-kaori-canonical-registry-filter' in rendered
    assert 'data-kaori-canonical-registry-footer' in rendered
    assert 'value="5"' in rendered
    assert 'data-kaori-blocked-state' not in rendered
    assert 'No Results' in rendered
    assert 'Clear Filters' in rendered
    assert 'No Ansible Connections' not in rendered
    assert 'Cluster Mutation Not Admitted' not in rendered


def test_lifecycle_workspace_uses_shared_hero_and_separate_operational_sections():
    hero = (ROOT / 'app/templates/infrastructure_automation/_hero.html').read_text()
    workspace = (ROOT / 'app/templates/infrastructure_automation/_lifecycle_workspace.html').read_text()
    assert "page_hero.context_header_status('Automation Control Plane', 'Execution Boundary', 'Not Admitted'" in hero
    assert 'data-kaori-automation-connection-registry' in workspace
    assert 'data-kaori-automation-lifecycle-posture' in workspace
    assert 'section_intro.render(' in workspace
    assert workspace.index('data-kaori-automation-lifecycle-posture') < workspace.index(
        'data-kaori-remote-review-evidence'
    )
    assert workspace.index('data-kaori-remote-review-evidence') < workspace.index(
        'id="infrastructure-automation-assets"'
    )
    assert 'components/states/_empty_state.html' in workspace
    assert 'Run Kubespray' not in workspace


def test_selected_source_only_connection_renders_lifecycle_only():
    app = create_app('testing')
    connection = SimpleNamespace(id=11, name='Kubespray Fixture', environment='development')
    details = {
        'connection': connection,
        'repository': 'OXY7O/kaori-operations',
        'source_revision': 'a' * 40,
        'source_state': 'not_checked',
        'preflight': {
            'state': 'blocked',
            'review_verified_gates': 0,
            'review_required_gates': 8,
            'governance_verified_gates': 0,
            'governance_required_gates': 2,
            'next_review_requirement': 'Revalidate the exact approved source.',
            'gates': [
                {
                    'key': 'execution_scope' if index == 9 else f'fixture_{index}',
                    'title': f'Fixture Gate {index}',
                    'state': 'blocked',
                    'reason': f'Fixture evidence {index}',
                }
                for index in range(1, 11)
            ],
        },
        'plan': {'state': 'not_generated', 'description': 'No review-only Plan.'},
        'can_inventory': True,
        'assets': {
            'is_empty': True,
            'state': 'blocked',
            'rows': [],
            'pagination': pagination_payload(build_pagination_window(total_items=0)),
        },
        'inventory_store': {'state': 'not_recorded', 'description': 'No provider receipt.', 'fingerprint': None},
        'pilot_access': {
            'reference_count': 3,
            'rows': [
                {
                    'name': f'pilot-{index}',
                    'role': 'control_plane' if index == 1 else 'worker',
                    'reference': 'Recorded',
                    'local_grant': 'No Current Record',
                    'remote_grant': 'No Current Record',
                    'trust': 'No Record',
                }
                for index in range(1, 4)
            ],
            'execution_authorized': False,
        },
        'cluster_bindings': [],
        'can_jobs': True,
        'remote_review': {'tone': 'unknown', 'label': 'Not Recorded', 'description': 'No review receipt.'},
        'remote_facts': {
            'state': 'recorded',
            'tone': 'attention',
            'label': 'Partial Facts Recorded',
            'description': 'Historical read-only facts committed; full preflight remains unverified.',
            'host_count': 3,
            'os_supported_count': 3,
            'capacity_sufficient_count': 2,
        },
        'jobs': [],
    }
    with app.test_request_context('/platform-operations/infrastructure-automation/'):
        rendered = render_template(
            PARTIAL,
            active_tab='lifecycle',
            connections=[connection],
            pagination=pagination_payload(build_pagination_window(total_items=1)),
            selected_query='',
            selected_connection_id=11,
            total_connections=1,
            details=details,
            can_jobs=True,
            can_inventory=True,
        )
        restricted = render_template(
            PARTIAL,
            active_tab='lifecycle',
            connections=[connection],
            pagination=pagination_payload(build_pagination_window(total_items=1)),
            selected_query='',
            selected_connection_id=11,
            total_connections=1,
            details=dict(details, can_jobs=False),
            can_jobs=False,
            can_inventory=True,
        )
    combined = {
        'state': 'partial',
        'tone': 'attention',
        'label': 'Partial Evidence Recorded',
        'description': 'Host observations are recorded as historical evidence, not Full Preflight.',
        'next_action': 'These observations cannot qualify a Plan until the remaining checks are verified.',
        'host_count': 3,
        'os_supported_count': 3,
        'capacity_sufficient_count': 3,
        'remaining': ('DNS Resolution', 'Final Result Verification'),
    }
    with app.test_request_context('/platform-operations/infrastructure-automation/'):
        for state, tone, label, message, next_action in (
            (
                'partial',
                'attention',
                'Partial Evidence Recorded',
                'Host observations are recorded as historical evidence, not Full Preflight.',
                'These observations cannot qualify a Plan until the remaining checks are verified.',
            ),
            (
                'pending',
                'pending',
                'Preflight In Progress',
                'KAORI is preparing or collecting the current read-only evidence.',
                'Wait for the result; do not start another attempt.',
            ),
            (
                'blocked',
                'blocked',
                'Preflight Incomplete',
                'No verified result from the latest attempt; older results are not reused.',
                'Review the recorded job outcome and reconcile cleanup before a new attempt.',
            ),
            (
                'pending',
                'pending',
                'Cancellation Pending',
                'Cancellation was requested; cleanup is not yet confirmed.',
                'Wait for verified cleanup; do not start another attempt.',
            ),
            (
                'blocked',
                'blocked',
                'Attempt Window Expired',
                'No verified result was recorded; cleanup is not proven by expiry.',
                'Review attempt evidence and reconcile cleanup before a new attempt.',
            ),
        ):
            combined.update(state=state, tone=tone, label=label, description=message, next_action=next_action)
            combined_rendered = render_template(
                PARTIAL,
                active_tab='lifecycle',
                connections=[connection],
                pagination=pagination_payload(build_pagination_window(total_items=1)),
                selected_query='',
                selected_connection_id=11,
                total_connections=1,
                details=dict(details, combined_technical=combined),
                can_jobs=True,
                can_inventory=True,
            )
            assert combined_rendered.count('data-kaori-combined-technical-evidence') == 1
            assert ('data-kaori-remote-facts-evidence' in combined_rendered) == (state != 'partial')
            assert ('data-kaori-previous-remote-facts' in combined_rendered) == (state != 'partial')
            assert ('Previously Recorded Facts' in combined_rendered) == (state != 'partial')
            if state != 'partial':
                assert 'Historical Evidence' in combined_rendered
                assert (
                    'Previous host observations remain recorded; the latest technical attempt is separate.'
                    in combined_rendered
                )
                assert '2/3' in combined_rendered and '3/3' in combined_rendered
            assert label in combined_rendered and message in combined_rendered and next_action in combined_rendered
            assert ('Remaining Checks' in combined_rendered) == (state == 'partial')
            assert ('data-kaori-combined-remaining-count' in combined_rendered) == (state == 'partial')
            assert ('Plan Eligibility' in combined_rendered) == (state == 'partial')
            assert 'Run Kubespray' not in combined_rendered
        combined_restricted = render_template(
            PARTIAL,
            active_tab='lifecycle',
            connections=[connection],
            pagination=pagination_payload(build_pagination_window(total_items=1)),
            selected_query='',
            selected_connection_id=11,
            total_connections=1,
            details=dict(details, combined_technical=combined, can_jobs=False),
            can_jobs=False,
            can_inventory=True,
        )
        assert 'data-kaori-combined-technical-evidence' not in combined_restricted
        plan_details = dict(
            details,
            plan={
                'state': 'current_for_review',
                'description': 'Exact review-only Plan.',
                'plan_fingerprint': 'a' * 64,
            },
            plan_acknowledgement={'state': 'review_required', 'can_acknowledge': True, 'can_revoke': False},
            plan_acknowledgement_fresh=False,
        )
        plan_rendered = render_template(
            PARTIAL,
            active_tab='lifecycle',
            connections=[connection],
            pagination=pagination_payload(build_pagination_window(total_items=1)),
            selected_query='',
            selected_connection_id=11,
            total_connections=1,
            details=plan_details,
            can_jobs=True,
            can_inventory=True,
        )
        assert 'Confirm Identity Required' in plan_rendered
        assert 'confirm_plan=11' in plan_rendered and 'plan_ref=' + 'a' * 64 in plan_rendered
        assert 'No decision will be recorded automatically.' in plan_rendered
        assert 'name="operation" value="acknowledge"' not in plan_rendered

    assert 'data-kaori-remote-review-evidence' not in restricted
    assert 'No review receipt.' not in restricted
    assert 'data-kaori-remote-facts-evidence' in rendered
    assert 'Partial Facts Recorded' in rendered
    assert 'Historical read-only facts committed; full preflight remains unverified.' in rendered
    assert 'data-kaori-remote-facts-evidence' not in restricted
    assert 'Partial Facts Recorded' not in restricted

    guidance = 'Have an independent checker verify the worker and the exact inventory.'
    assert guidance in rendered and guidance in restricted
    assert rendered.count('data-kaori-inline-remote-review') == 1
    assert 'data-kaori-inline-remote-review' not in restricted
    assert 'aria-label="Immutable Plan"' in restricted
    for label in (
        'Kubespray Fixture',
        'Validation Required',
        '0/8',
        '0/2',
        'Not Generated',
        'Cluster Mutation Not Admitted',
    ):
        assert label in rendered
    assert 'No Ansible Connections' not in rendered
    assert 'Run Kubespray' not in rendered
    assert 'No Registered Hosts' not in rendered
    assert 'No Automation Executions' not in rendered
    assert 'data-kaori-automation-lifecycle-posture' in rendered
    assert 'automation-readiness-heading' in rendered
    assert 'automation-readiness-gates-guide' in rendered
    assert 'automation-committed-evidence-guide-tooltip' in rendered
    assert 'Reviewed Git source is not SSH or worker admission.' in rendered
    assert 'A review-only Plan does not authorize execution.' in rendered
    assert 'automation-readiness-evidence-heading' in rendered
    assert 'data-kaori-table-header-actions' in rendered
    assert rendered.count('data-kaori-readiness-group') == 3
    assert 'Source &amp; Target' in rendered
    assert 'Technical Evidence' in rendered
    assert 'Execution Governance' in rendered
    assert rendered.count('0/4 Ready') == 2
    assert '0/2 Ready' in rendered
    for index in range(1, 4):
        assert f'aria-controls="automation-readiness-detail-{index}"' in rendered
        assert f'id="automation-readiness-detail-{index}"' in rendered
    assert rendered.index('id="automation-readiness-detail-1"') < rendered.index('Fixture Gate 1')
    assert rendered.index('Fixture Gate 4') < rendered.index('id="automation-readiness-detail-2"')
    assert rendered.index('Fixture Gate 8') < rendered.index('id="automation-readiness-detail-3"')
    assert rendered.count('Fixture evidence ') == 10
    assert 'Fixture evidence 10' in rendered
    assert 'Revalidate the exact approved source.' in rendered
    assert 'View Inventory' in rendered
    assert 'connection_id=11' in rendered
    assert 'No review receipt.' in rendered
    assert 'a' * 40 in rendered
    assert 'data-kaori-pilot-access-progress' in rendered
    assert 'Host Access &amp; Trust' in rendered
    assert rendered.index('id="automation-host-access-heading"') < rendered.index('data-kaori-pilot-access-progress')

    assert '3/3 host references recorded' in rendered
    assert 'data-kaori-pilot-access-summary' in rendered
    assert rendered.count('3/3 host references recorded') == 1
    assert 'Local: 0/3' in rendered
    assert 'Remote drafts: 0/3' in rendered
    assert 'SSH trust: 0/3' in rendered
    assert 'Drafts do not grant access.' in rendered
    assert 'Local and SSH trust count active records only.' in rendered
    assert 'automation-pilot-access-guide-tooltip' in rendered
    assert 'data-kaori-pilot-access-next-step' not in rendered
    assert 'Next step: Request credential review' in rendered
    assert 'No Current Record' in rendered
    assert 'No Record' in rendered
    assert (
        rendered.index('aria-label="Immutable Git Source"')
        < rendered.index('aria-label="Remote Preflight Review"')
        < rendered.index('aria-label="Immutable Plan"')
    )
    assert 'pilot-3' in rendered
    assert 'Execution Not Admitted' in rendered


def test_automation_hero_uses_compact_description_and_three_metadata_items():
    hero = (ROOT / 'app/templates/infrastructure_automation/_hero.html').read_text()
    assert 'Manage governed automation and review committed execution evidence.' in hero
    assert hero.count('page_hero.meta_label(') == 3
    assert "page_hero.meta_label('layers-3', '1 Available Profile')" in hero
    assert 'page_hero.metadata_row_classes()' in hero


def test_overview_has_no_connection_selector_or_scoped_details():
    app = create_app('testing')
    with app.test_request_context('/platform-operations/infrastructure-automation/'):
        rendered = render_template(
            PARTIAL,
            active_tab='overview',
            total_connections=2,
            selected_connection_id=None,
            details=None,
            overview={'host_assignments': 6, 'cluster_bindings': 0, 'executions': None},
        )
    assert 'Automation Overview' not in rendered
    assert 'Automation Estate' in rendered
    assert 'Jobs view permission is required to see recent runs.' in rendered
    assert 'Host Assignments' in rendered
    assert 'Restricted' in rendered
    assert 'data-kaori-automation-selected-scope' not in rendered
    assert 'data-kaori-canonical-registry-filter' not in rendered
    assert 'data-kaori-automation-lifecycle-posture' not in rendered
    assert 'data-kaori-tab-variant="integrated-workspace-server"' in rendered


def test_tabs_preserve_scope_and_isolate_inventory_from_execution_history():
    app = create_app('testing')
    connection = SimpleNamespace(id=11, name='Kubespray Fixture', environment='development')
    details = {
        'connection': connection,
        'repository': 'OXY7O/kaori-operations',
        'can_inventory': True,
        'assets': {
            'is_empty': True,
            'state': 'blocked',
            'rows': [],
            'fingerprint': 'a' * 64,
            'pagination': pagination_payload(build_pagination_window(total_items=0)),
        },
        'inventory_store': {'state': 'not_recorded', 'description': 'No provider receipt.', 'fingerprint': None},
        'cluster_bindings': [],
        'can_jobs': True,
        'jobs': [],
    }
    with app.test_request_context('/platform-operations/infrastructure-automation/'):
        details['source_state'] = 'checked'
        context = dict(
            total_connections=1,
            selected_connection_id=11,
            details=details,
            pagination=pagination_payload(build_pagination_window(total_items=1)),
            selected_query='',
        )
        details['runtime_preparation_available'] = False
        details['inventory_preview_available'] = True
        inventory = render_template(PARTIAL, active_tab='inventory', **context)
        review_inventory = render_template(PARTIAL, active_tab='inventory', review_event='7', **context)
        executions = render_template(PARTIAL, active_tab='executions', **context)
        details['inventory_preview_available'] = False
        restricted_inventory = render_template(PARTIAL, active_tab='inventory', **context)
    assert 'data-kaori-inventory-check' in inventory
    evidence_header = inventory.split('data-kaori-inventory-evidence-header', 1)[1].split('</header>', 1)[0]
    assert 'Check Inventory Configuration' in evidence_header
    assert 'data-lucide="clipboard-check"' in evidence_header
    assert evidence_header.count('Check Inventory Configuration') == 1
    assert 'data-dialog-target="automation-inventory-check-11"' in evidence_header
    assert 'text-kaori-primary' not in evidence_header.split('data-kaori-inventory-check', 1)[1]
    check_dialog = inventory.split('id="automation-inventory-check-11"', 1)[1].split('</dialog>', 1)[0]
    assert 'hx-target="#automation-inventory-check-content-11"' in check_dialog
    assert 'hx-target="#automation-inventory-publication-status-content-11"' in evidence_header
    assert 'id="automation-inventory-publication-status-content-11"' in inventory
    assert 'name="pod_cidr"' in check_dialog and 'name="service_cidr"' in check_dialog
    body, footer = check_dialog.split('<footer', 1)
    assert 'id="automation-inventory-check-form-11"' in body
    form_card = body.split('<fieldset', 1)[1].split('</fieldset>', 1)[0]
    assert 'Check Configuration' in form_card
    assert 'Read-Only Preview' in form_card
    assert 'data-kaori-dialog-close' in footer and '>Close</button>' in footer
    assert 'Check Configuration' not in footer
    assert 'Checking does not submit a review request.' in footer
    assert footer.index('Checking does not submit a review request.') < footer.index('>Close</button>')
    assert 'data-dialog-target="automation-inventory-fingerprint-11"' in evidence_header
    assert 'a' * 64 not in evidence_header
    assert 'View SHA-256' not in inventory
    fingerprint_dialog = inventory.split('id="automation-inventory-fingerprint-11"', 1)[1].split('</dialog>', 1)[0]
    assert 'data-kaori-native-dialog' in fingerprint_dialog
    assert 'Inventory fingerprint' in fingerprint_dialog
    assert 'SHA-256' in fingerprint_dialog
    assert 'data-kaori-copy-source' in fingerprint_dialog
    assert 'aria-label="Copy inventory fingerprint"' in fingerprint_dialog
    assert 'a' * 64 in fingerprint_dialog
    assert 'Match this fingerprint to the review or Plan.' in fingerprint_dialog
    fingerprint_body, fingerprint_footer = fingerprint_dialog.split('<footer', 1)
    assert 'Snapshot fingerprint' in fingerprint_body
    assert fingerprint_body.index('SHA-256') < fingerprint_body.index('data-kaori-copy-button')
    assert 'Copying does not change the inventory.' in fingerprint_footer
    assert '>Close</button>' in fingerprint_footer and 'data-kaori-copy-button' not in fingerprint_footer
    assert fingerprint_dialog.index('data-kaori-copy-source') < fingerprint_dialog.index('data-kaori-copy-button')
    assert inventory.count('a' * 64) == 1
    assert 'id="automation-inventory-review-11"' not in inventory
    review_modal = review_inventory.split('id="automation-inventory-review-11"', 1)[1].split('</dialog>', 1)[0]
    assert 'data-kaori-dialog-auto-open' in review_modal
    assert 'request_event=7' in review_modal
    assert 'name="pod_cidr"' not in review_modal
    assert 'name="service_cidr"' not in review_modal
    assert 'Sign in again to check inventory configuration.' not in inventory
    assert '/platform-operations/infrastructure-automation/11/inventory-preview' in inventory
    assert 'Check Inventory Configuration' not in restricted_inventory
    assert 'Check Inventory Configuration' not in executions
    assert 'No Registered Hosts' in inventory
    assert 'No Cluster Associations' in inventory
    assert 'Host Registry' in inventory
    assert inventory.count('Register Host &amp; Role') == 1
    assert 'data-kaori-table-header-actions' in inventory
    assert 'automation-host-registry-guide' in inventory
    assert 'data-kaori-automation-inventory-posture' in inventory
    assert 'data-kaori-host-registration-onboarding' not in inventory
    assert 'Before You Register' not in inventory
    assert 'automation-hosts-heading' in inventory
    assert 'automation-inventory-evidence-heading' in inventory
    assert 'Source Checked' in inventory
    assert 'No Provider Inventory Receipt' in inventory
    assert 'data-kaori-canonical-registry-filter' in inventory
    assert 'data-kaori-canonical-registry-footer' in inventory
    assert 'name="asset_q"' in inventory
    assert 'name="asset_role"' in inventory
    assert 'name="asset_ssh"' in inventory
    assert 'Clear Filters' not in inventory
    assert 'Management Endpoint' in inventory
    assert 'Inventory Evidence' in inventory
    assert (
        inventory.index('id="infrastructure-automation-assets"')
        < inventory.index('id="automation-inventory-associations-heading"')
        < inventory.index('data-kaori-inventory-evidence-header')
    )
    assert 'Review inventory receipts and linked Kubernetes clusters.' in inventory
    assert 'No Automation Executions' not in inventory
    assert 'No Automation Executions' in executions
    assert 'No Registered Hosts' not in executions
    assert 'connection_id=11' in inventory
    assert 'connection_id=11' in executions
    assert 'Change Connection' in inventory
    import re

    for label in (
        'Change Connection',
        'Manage Connection',
        'Register Host &amp; Role',
        'Fingerprint',
        'Check Inventory Configuration',
    ):
        action = re.search(r'<(?:a|button)\b[^>]*class="([^"]+)"[^>]*>\s*<i[^>]+></i>\s*' + label + r'\s*</', inventory)
        assert action is not None, label
        assert {'min-h-8', 'px-2.5', 'text-xs', 'shrink-0', 'whitespace-nowrap'} <= set(action.group(1).split()), label


def test_profile_catalog_distinguishes_available_and_planned_workspaces():
    app = create_app('testing')
    with app.test_request_context('/platform-operations/infrastructure-automation/?tab=profiles'):
        rendered = render_template(
            PARTIAL,
            active_tab='profiles',
            total_connections=1,
            selected_connection_id=None,
            details=None,
        )
    for label in ('Kubernetes Lifecycle', 'Linux Hosts', 'Middleware &amp; Database', 'Network Automation'):
        assert label in rendered
    assert rendered.count('Open Workspace') == 1
    assert rendered.count('>Unavailable</span>') == 3
    assert 'data-kaori-automation-selected-scope' not in rendered
    assert 'data-kaori-canonical-registry-filter' not in rendered


def test_automation_overview_reuses_tenant_estate_components():
    template = (ROOT / 'app/templates/infrastructure_automation/_overview.html').read_text()
    assert 'resource_posture_grid.render(estate_metrics, columns=5)' in template
    assert 'operational_section_card.render(' in template
    assert 'Operational Attention & Activity' not in template
    assert 'data-kaori-automation-oversight' in template
    assert 'xl:grid-cols-2' not in template
    assert 'Needs Attention' not in template
    assert "section_intro.render('Automation at a glance'," in template
    assert 'operational_section_card.shell_classes()' in template
    assert 'On the roadmap' in template
    assert 'bg-surface-hover' not in template
    assert 'operational_metric_card' not in template
    assert 'workspace_summary_card' not in template


def test_primary_navigation_precedes_hero_and_covers_foundation_surfaces():
    workspace = (ROOT / 'app/templates/infrastructure_automation/_lifecycle_workspace.html').read_text()
    assert workspace.index('workspace_tabs.render_navigation(') < workspace.index(
        'infrastructure_automation/_hero.html'
    )
    assert 'class="min-w-0 space-y-6"' in workspace
    assert 'data-kaori-automation-navigation' in workspace
    assert 'workspace_tabs.header_band_classes()' in workspace
    assert 'data-kaori-page-navigation-header' in workspace
    assert 'header=true' in workspace
    assert 'class="pointer-events-none absolute inset-x-0 top-full"' in workspace
    navigation_index = workspace.index('data-kaori-automation-navigation')
    loading_index = workspace.index("loading_bar.render('infrastructure-automation-loading'")
    hero_index = workspace.index('infrastructure_automation/_hero.html')
    assert navigation_index < loading_index < hero_index
    tabs = workspace[navigation_index:loading_index]
    assert "hx_target='#infrastructure-automation-results'" in tabs
    assert 'hx_indicator' not in tabs
    assert 'hx-indicator="#infrastructure-automation-loading"' in workspace[hero_index:]
    chooser = workspace[:hero_index] if 'Add Connection' in workspace[:hero_index] else workspace[hero_index:]
    import re

    assert re.search(
        r'class="{{ table_ui.action_classes\(\) }} shrink-0 whitespace-nowrap">\s*<i[^>]+></i>\s*Add Connection\s*</a>',
        chooser,
    )
    hero = (ROOT / 'app/templates/infrastructure_automation/_hero.html').read_text()
    assert 'Back to {{ destination_label }}' in hero
    for label in (
        'Overview',
        'Hosts & Inventories',
        'Profiles',
        'Patching',
        'Plans',
        'Runs & Evidence',
        'Schedules',
        'Compliance',
    ):
        assert label in workspace
    overview = (ROOT / 'app/templates/infrastructure_automation/_overview.html').read_text()
    assert '_profiles.html' not in overview


def test_planned_capabilities_remain_read_only_after_source_registration():
    app = create_app('testing')
    with app.test_request_context('/platform-operations/infrastructure-automation/'):
        for tab, label in (
            ('patching', 'Patch Discovery'),
            ('schedules', 'Scheduled Discovery'),
            ('compliance', 'Baseline Evaluation'),
        ):
            rendered = render_template(
                PARTIAL, active_tab=tab, total_connections=1, selected_connection_id=None, details=None
            )
            assert f'data-kaori-automation-planned="{tab}"' in rendered
            assert label in rendered
            assert 'Planned' in rendered
            assert 'data-kaori-automation-selected-scope' not in rendered
            assert '<form' not in rendered
            assert 'Run Kubespray' not in rendered


def _render_capability_overview(overview):
    app = create_app('testing')
    with app.test_request_context('/platform-operations/infrastructure-automation/'):
        return render_template('infrastructure_automation/_overview.html', total_connections=1, overview=overview)


def test_overview_groups_all_capabilities_in_one_card():
    rendered = _render_capability_overview(
        {'host_assignments': 3, 'cluster_bindings': 0, 'executions': 0, 'latest_job': None}
    )
    assert rendered.count('id="automation-capability-overview-card"') == 1
    assert rendered.index('Automation at a glance') < rendered.index('id="automation-capability-overview-card"')
    for label in ('Inventory &amp; Profiles', 'Plans &amp; Execution', 'On the roadmap', '3 Planned'):
        assert label in rendered
    for label in ('Patching', 'Schedules', 'Compliance'):
        assert label in rendered
    for tab in ('inventory', 'profiles', 'plans', 'runs-evidence'):
        assert f'tab={tab}' in rendered
    for tab in ('patching', 'schedules', 'compliance'):
        assert f'tab={tab}' not in rendered
    assert 'No runs recorded yet.' in rendered
    assert 'Next Step' not in rendered
    assert 'connection_id=' not in rendered
    assert '<form' not in rendered


def test_overview_shows_only_the_latest_recorded_run_inline():
    rendered = _render_capability_overview(
        {
            'host_assignments': 3,
            'cluster_bindings': 0,
            'executions': 1,
            'latest_job': SimpleNamespace(
                operation='kubespray_provision', status='failed', created_at=datetime(2026, 12, 21, tzinfo=UTC)
            ),
        }
    )
    assert 'Kubespray Provision' in rendered
    assert 'Failed' in rendered
    assert 'No runs recorded yet.' not in rendered
    assert '<table' not in rendered


def test_overview_latest_job_is_permission_gated_and_ansible_scoped(monkeypatch):
    from app.config.testing import TestingConfig
    from app.extensions.db import db
    from app.infrastructure_automation.workspace import build_automation_overview
    from app.models.integration import IntegrationInstance
    from app.models.job import JobExecution

    monkeypatch.setattr(TestingConfig, 'SQLALCHEMY_DATABASE_URI', 'sqlite://')
    monkeypatch.setattr(TestingConfig, 'SQLALCHEMY_ENGINE_OPTIONS', {}, raising=False)
    app = create_app('testing')
    with app.app_context():
        IntegrationInstance.__table__.create(db.engine)
        JobExecution.__table__.create(db.engine)
        for connection_id, provider in ((11, 'ansible'), (12, 'other')):
            db.session.add(
                IntegrationInstance(
                    id=connection_id,
                    integration_type='configuration_automation',
                    provider_key=provider,
                    adapter_key='ansible',
                    name=f'Lab {connection_id}',
                    environment='development',
                )
            )
        db.session.flush()
        for job_id, connection_id, operation, parent_id in (
            (1, 11, 'older_ansible_run', None),
            (2, 11, 'latest_ansible_run', None),
            (3, 12, 'different_provider_run', None),
        ):
            db.session.add(
                JobExecution(
                    id=job_id,
                    public_id=f'fixture-{job_id}',
                    job_type=operation,
                    operation=operation,
                    queue_name='automation',
                    status='queued',
                    integration_type='configuration_automation',
                    integration_instance_id=connection_id,
                    deduplication_key=f'fixture-{job_id}',
                    parameter_fingerprint='a' * 64,
                    created_at=datetime(2026, 12, job_id, tzinfo=UTC),
                    parent_job_id=parent_id,
                )
            )
        db.session.commit()
        overview = build_automation_overview(can_jobs=True, can_inventory=False)['overview']
        assert overview['executions'] == 2
        assert overview['latest_job'].operation == 'latest_ansible_run'
        restricted = build_automation_overview(can_jobs=False, can_inventory=False)['overview']
        assert restricted['executions'] is None
        assert restricted['latest_job'] is None


def test_overview_restricted_capabilities_do_not_expose_run_or_inventory_links():
    rendered = _render_capability_overview(
        {
            'host_assignments': None,
            'cluster_bindings': None,
            'executions': None,
            'latest_job': SimpleNamespace(operation='hidden_operation'),
        }
    )
    assert 'Jobs view permission is required to see recent runs.' in rendered
    assert 'Hidden Operation' not in rendered
    for tab in ('runs-evidence', 'inventory', 'plans'):
        assert f'tab={tab}' not in rendered
    assert 'tab=profiles' in rendered


def test_automation_hero_keeps_registration_and_execution_admission_independent():
    app = create_app('testing')
    with app.test_request_context('/platform-operations/infrastructure-automation/'):
        registered = render_template('infrastructure_automation/_hero.html', total_connections=1)
        empty = render_template('infrastructure_automation/_hero.html', total_connections=0)
    assert 'Not Admitted' in registered
    assert registered.count('>Not Admitted</span>') == 1
    assert 'Open Ansible Integrations' in registered
    assert 'data-kaori-hero-header-accessory="status"' in registered
    assert 'Not Admitted' in empty
    assert 'Register a source connection to begin.' in empty
    assert 'Open Ansible Integrations' not in empty
    assert 'data-kaori-hero-cta="integration-navigation"' not in empty


def test_host_registry_keeps_actions_and_endpoint_evidence_permission_scoped() -> None:
    app = create_app('testing')
    connection = SimpleNamespace(id=11, name='Kubespray Fixture', environment='development')
    details = {
        'connection': connection,
        'repository': 'OXY7O/kaori-operations',
        'can_inventory': False,
        'assets': {
            'is_empty': False,
            'state': 'requires_trust_admission',
            'fingerprint': 'a' * 64,
            'role_counts': {'control_plane': 1, 'worker': 0},
            'pagination': pagination_payload(build_pagination_window(total_items=1)),
            'rows': [
                {
                    'id': '11111111-1111-4111-8111-111111111111',
                    'name': 'control-01',
                    'role': 'control_plane',
                    'address': '10.1.2.3',
                    'ssh_port': 22,
                }
            ],
        },
        'inventory_store': {'state': 'not_recorded', 'description': 'No provider receipt.', 'fingerprint': None},
        'cluster_bindings': [],
        'can_jobs': False,
    }
    with app.test_request_context('/platform-operations/infrastructure-automation/'):
        context = {
            'total_connections': 1,
            'selected_connection_id': 11,
            'details': details,
            'pagination': pagination_payload(build_pagination_window(total_items=1)),
            'selected_query': '',
        }
        restricted = render_template(PARTIAL, active_tab='inventory', **context)
        details['can_inventory'] = True
        populated = render_template(PARTIAL, active_tab='inventory', **context)
        details['assets'].update(
            registered_count=1,
            query='missing',
            role_filter='worker',
            ssh_filter='custom',
            rows=[],
            pagination=pagination_payload(build_pagination_window(total_items=0)),
        )
        filtered = render_template(PARTIAL, active_tab='inventory', **context)
        details['assets']['state'] = 'blocked'
        details['assets']['reason'] = 'Inventory is not qualified.'
        blocked = render_template(PARTIAL, active_tab='inventory', **context)
    assert 'Inventory view permission is required' in restricted
    for rendered in (restricted, blocked):
        assert '10.1.2.3' not in rendered
        assert 'control-01' not in rendered
    assert 'Register Host &amp; Role' not in restricted
    assert 'Inventory Not Qualified' in blocked
    assert populated.count('Register Host &amp; Role') == 1
    assert 'control-01' in populated
    assert '10.1.2.3:22' in populated
    assert 'SSH Trust Required' in populated
    assert 'data-kaori-canonical-registry-footer' in populated
    assert 'Run Kubespray' not in populated
    assert 'No Matching Hosts' in filtered
    assert 'No Registered Hosts' not in filtered
    assert 'Clear Filters' in filtered
    header = filtered.split('data-kaori-table-header-actions', 1)[1].split('</header>', 1)[0]
    assert header.index('Clear Filters') < header.index('Register Host &amp; Role')
    assert 'name="asset_role" value="worker"' in filtered
    assert 'name="asset_ssh" value="custom"' in filtered
    assert 'Clear Filters' not in restricted
    assert 'Clear Filters' not in blocked
    assert 'name="asset_q" value="missing"' in filtered
    assert 'data-kaori-canonical-registry-footer' in filtered
    assert 'Registered Hosts' in filtered
    assert 'control-01' not in filtered
    assert '10.1.2.3' not in filtered
    assert 'data-kaori-host-registration-onboarding' not in populated
    assert 'data-kaori-host-registration-onboarding' not in blocked
    assert 'Not Qualified' in blocked
    assert 'Restricted' in restricted


def test_kubespray_issuer_setup_keeps_file_export_out_of_daily_modal():
    source = (ROOT / 'app/templates/infrastructure_automation/_lifecycle_workspace.html').read_text()
    overview = (ROOT / 'app/templates/secrets_pki/overview.html').read_text()
    issuer = (ROOT / 'app/templates/secrets_pki/issuer_preparation.html').read_text()
    assert source.count("record_actions.view_more('automation-issuer-setup-guide'") == 1
    assert "record_detail_modal.render('automation-issuer-setup-guide'" in source
    assert 'Download Setup Request' not in source and "download='setup-request'" not in source
    assert 'secrets_pki.issuer_preparation' not in overview
    assert 'Back to Kubespray' in issuer
    assert "url_for('platform_operations.infrastructure_automation.issuer_setup', download='setup-request')" in issuer


def test_receipt_check_reuses_inline_notice_even_when_modal_is_open():
    source = (ROOT / 'app/templates/infrastructure_automation/_lifecycle_workspace.html').read_text()
    notice = (ROOT / 'app/templates/infrastructure_automation/_issuer_receipt_status.html').read_text()
    actions = source.split('{% set readiness_actions %}', 1)[1].split('{% endset %}', 1)[0]
    dialog = source.split("record_detail_modal.render('automation-issuer-setup-guide'", 1)[1].split('{% endcall %}', 1)[
        0
    ]
    assert actions.index('Cluster Mutation Not Admitted') < actions.index('OpenBao Issuer Setup')
    assert 'Check Signed Receipt' in dialog
    assert "action_button.classes('secondary')" in dialog
    assert 'issuer_setup_scoped_receipt_status' in dialog
    assert 'hx-target="#automation-issuer-receipt-result"' in dialog
    assert 'role="status"' in dialog and 'aria-atomic="true"' in dialog
    assert 'components/operational_callout.html' in notice
    assert 'For local review, the receipt must match the approved requester and Super Admin.' in notice
    assert 'KAORI has not verified a receipt' not in notice
    assert 'data-kaori-issuer-receipt-header' in dialog
    assert 'Signed deployment receipt verified' in notice
    assert 'Enrollment and Run are separate checks.' in notice
    assert 'View Setup Status' not in dialog


def test_receipt_checked_feedback_is_integrated_into_callout():
    app = create_app('testing')
    template = 'infrastructure_automation/_issuer_receipt_status.html'
    with app.test_request_context():
        for verified in (True, False):
            before = render_template(template, receipt_verified=verified, receipt_checked=False)
            after = render_template(template, receipt_verified=verified, receipt_checked=True)
            assert 'Checked just now' not in before
            assert 'data-kaori-callout-metadata' not in before
            assert 'data-kaori-callout-metadata' in after
            assert after.index('data-kaori-callout-metadata') < after.index('</article>')
            assert after.count('Checked just now') == 1


def test_issuer_review_explains_the_out_of_band_deployment_step():
    source = (ROOT / 'app/templates/infrastructure_automation/_issuer_setup_review.html').read_text()
    assert 'does not sign a receipt' in source
    assert 'No request file is uploaded to OpenBao' in source
    assert 'Verify Receipt and Notify Requester' in source
    assert 'components/action_button.html' in source
    assert "action_button.classes('primary')" in source
    assert "action_label='Confirm Identity'" in source
    assert "operational_callout.render('Confirm Identity Required'" in source


def test_pending_issuer_review_keeps_expiry_in_status_column():
    app = create_app('testing')
    template = 'infrastructure_automation/_issuer_setup_review.html'
    with app.test_request_context():
        html = render_template(
            template, setup={'state': 'pending', 'expires_at': '2026-12-26T12:30:00Z'}, connection_id=2
        )
    assert 'data-kaori-issuer-review-meta' in html
    assert (
        html.index('data-kaori-issuer-review-meta')
        < html.index('data-kaori-issuer-review-status')
        < html.index('data-kaori-issuer-review-expiry')
    )
    assert '<time' in html and '2026-12-26 12:30' in html
    assert 'Request sent to the Super Admin Inbox.' in html
    assert 'data-kaori-issuer-review-form' not in html


def test_issuer_review_explains_stale_checker_session_before_submission():
    app = create_app('testing')
    template = 'infrastructure_automation/_issuer_setup_review.html'
    pending = {
        'state': 'pending',
        'can_approve': True,
        'deployment_ref': 'a' * 64,
        'revision': 2,
    }
    with app.test_request_context():
        stale = render_template(template, setup={**pending, 'recent_sign_in_required': True}, connection_id=2)
        assert 'Your session and request stay open.' in stale
        assert 'data-kaori-issuer-review-confirmation' in stale and 'bg-status-warning-soft' in stale
        assert 'within 5 minutes' in stale
        assert 'Confirm Identity' in stale
        assert 'data-kaori-issuer-review-form' not in stale
        fresh = render_template(template, setup=pending, connection_id=2)
        assert 'data-kaori-issuer-review-form' in fresh
        assert 'Approve Setup Request' in fresh
        assert 'data-kaori-issuer-review-action-row' in fresh
        assert 'htmx-indicator sr-only' in fresh
        request = render_template(template, setup={'state': None, 'can_request': True}, connection_id=2)
        assert 'Request Setup Review' in request
        assert 'data-kaori-issuer-review-confirmation' not in request


def test_verified_issuer_setup_offers_existing_enrollment_only_for_eligible_scope():
    app = create_app('testing')
    template = 'infrastructure_automation/_issuer_setup_review.html'
    setup = {'deployment_ref': 'a' * 64, 'revision': 2, 'state': 'verified', 'receipt_verified': True}
    with app.test_request_context():
        for state, verified, available in (
            ('pending', False, True),
            ('approved', True, True),
            ('verified', False, True),
            ('verified', True, False),
            ('verified', True, True),
        ):
            html = render_template(
                template,
                setup={**setup, 'state': state, 'receipt_verified': verified, 'enrollment_entry_available': available},
                connection_id=2,
            )
            assert ('Continue to Issuer Enrollment' in html) == (state == 'verified' and verified and available)
            assert 'Download Setup Request' not in html


def test_host_access_panel_explains_next_blocker():
    app = create_app('testing')
    template = '_pilot_access_progress.html'
    with app.test_request_context():
        for reference, local_grant, remote_grant, trust, expected in (
            (
                'Not Recorded',
                'Reference Required',
                'Reference Required',
                'Reference Required',
                'Link an approved SSH credential',
            ),
            ('Recorded', 'No Current Record', 'No Current Record', 'No Record', 'Request credential review'),
            ('Recorded', 'Draft Recorded', 'Draft Recorded', 'Active Record', 'Request credential review'),
            ('Recorded', 'Active Record', 'No Current Record', 'Active Record', 'Request credential review'),
            ('Recorded', 'Active Record', 'Active Record', 'Active Record', 'Request credential review'),
            ('Recorded', 'Active Record', 'Draft Recorded', 'No Record', 'Verify the SSH host keys'),
            ('Recorded', 'Active Record', 'Draft Recorded', 'Active Record', 'Review preflight requirements'),
        ):
            html = render_template(
                f'infrastructure_automation/{template}',
                details={
                    'pilot_access': {
                        'reference_count': 0 if reference == 'Not Recorded' else 3,
                        'rows': [
                            {
                                'name': f'pilot-{index}',
                                'role': 'control_plane' if index == 1 else 'worker',
                                'reference': reference,
                                'local_grant': local_grant,
                                'remote_grant': remote_grant,
                                'trust': trust,
                            }
                            for index in range(1, 4)
                        ],
                    },
                },
            )
            assert expected in html
            assert 'Remote counts draft records only.' in html
            assert f'Next step: {expected}' in html
            assert html.count('host references recorded') == 1
            assert 'Execution Not Admitted' in html
            assert 'name="private_key"' not in html


def test_inventory_preview_uses_config_only(monkeypatch):
    from inspect import unwrap

    import pytest
    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import plan_routes

    app = create_app('testing')
    conn = SimpleNamespace(id=11)
    monkeypatch.setattr(plan_routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(plan_routes, 'login_fresh', lambda: True)
    actor = SimpleNamespace(id=9, auth_source='database', is_super_admin=False, has_permission=lambda _: False)
    monkeypatch.setattr(plan_routes, 'current_user', actor)
    monkeypatch.delenv('KAORI_LOCAL_INVENTORY_PROVIDER_ID', raising=False)
    monkeypatch.setattr(plan_routes, 'has_recent_kaori_admission', lambda *args, **kwargs: False)
    monkeypatch.setattr(plan_routes, 'get_enrollment_connection', lambda connection_id: conn)
    monkeypatch.setattr(plan_routes, 'is_source_only_inventory_preparation', lambda connection: connection is conn)
    monkeypatch.setattr(plan_routes, 'validate_csrf', lambda value: None)
    monkeypatch.setattr(plan_routes, 'render_template', lambda name, **values: dict(template=name, **values))
    calls = []

    def preview(**kwargs):
        calls.append(kwargs)
        return {'control_planes': 1, 'workers': 2}

    monkeypatch.setattr(plan_routes, 'preview_inventory_configuration', preview)
    handler = unwrap(plan_routes.inventory_preview)
    with app.test_request_context(method='GET'):
        assert handler(11)['template'] == 'infrastructure_automation/inventory_preview.html'
    payload = {'csrf_token': 'test', 'pod_cidr': '10.233.64.0/18', 'service_cidr': '10.233.0.0/18'}
    with app.test_request_context(method='POST', data={**payload, 'publish': 'true'}):
        with pytest.raises(HTTPException) as denied:
            handler(11)
        assert denied.value.code == 400
    assert calls == []
    with app.test_request_context(
        method='POST',
        data=payload,
        headers={'HX-Request': 'true', 'HX-Target': 'automation-inventory-check-content-11'},
    ):
        result = handler(11)
        assert result['template'] == 'infrastructure_automation/_inventory_check_content.html'
        assert result['preview'] == {'control_planes': 1, 'workers': 2}
        assert result['review_sign_in_required'] is True
    monkeypatch.setattr(
        plan_routes,
        'build_automation_workspace',
        lambda **kwargs: {'details': {'connection': conn}} if kwargs['connection_id'] == 11 else {},
    )
    with app.test_request_context(method='POST', data=payload):
        fallback = handler(11)
        assert fallback['template'] == 'infrastructure_automation/index.html'
        assert fallback['active_tab'] == 'inventory'
        assert fallback['inventory_check_fallback']['preview'] == {'control_planes': 1, 'workers': 2}
        assert fallback['inventory_check_fallback']['pod_cidr'] == payload['pod_cidr']
    with app.test_request_context():
        dialog = render_template(
            'infrastructure_automation/_inventory_check_dialog.html',
            details=fallback['details'],
            inventory_check_fallback=fallback['inventory_check_fallback'],
        )
    assert 'data-kaori-dialog-auto-open' in dialog
    assert 'Configuration Checked' in dialog
    assert f'value="{payload["pod_cidr"]}"' in dialog
    actor.is_super_admin = True
    with app.test_request_context('/inventory-preview?request_event=7', method='GET'):
        result = handler(11)
        assert result.status_code == 302
        assert 'tab=inventory' in result.location and 'review_event=7' in result.location
    import re
    from html import unescape

    with app.test_request_context():
        dialog = render_template(
            'infrastructure_automation/_inventory_review_dialog.html',
            details={'connection': {'id': 11, 'name': 'Test lab'}},
            review_event=7,
        )
    loader = re.search(r'<div id="([^"]+)"[^>]+hx-get="([^"]+)"[^>]+hx-target="this"', dialog)
    assert loader is not None
    assert 'hx-select="[data-inventory-review-fragment]"' in dialog
    target, endpoint = loader.groups()
    with app.test_request_context(
        unescape(endpoint),
        headers={'HX-Request': 'true', 'HX-Target': target},
    ):
        result = handler(11)
        assert result['template'] == 'infrastructure_automation/_inventory_review_content.html'
        assert result['error'] == 'Sign in again to review this inventory request.'
        assert result['decision_request'] is None
    with app.test_request_context(
        unescape(endpoint),
        headers={'HX-Request': 'true', 'HX-Target': 'automation-inventory-review-11-content'},
    ):
        with pytest.raises(HTTPException) as wrong_target:
            handler(11)
        assert wrong_target.value.code == 400
    with app.test_request_context():
        fragment = render_template(
            result['template'], connection_id=11, preview=None, error=result['error'], decision_request=None
        )
    assert f'id="{target}"' in fragment
    assert 'data-inventory-review-fragment' in fragment
    assert '<dialog' not in fragment
    assert 'Approve Inventory Review' not in fragment
    with app.test_request_context():
        review = render_template(
            result['template'],
            connection_id=11,
            preview={'control_planes': 1, 'workers': 2},
            pod_cidr=payload['pod_cidr'],
            service_cidr=payload['service_cidr'],
            decision_request='confirmed-snapshot',
        )
    body, footer = review.split('<footer', 1)
    assert 'Read-only snapshot' in body
    assert payload['pod_cidr'] in body and payload['service_cidr'] in body
    assert 'Protected review unavailable' in body
    assert 'Approve Inventory Review' not in body
    assert '<form' not in body
    assert 'inventory-publication-decision' not in body
    assert 'Close' in footer and 'Approval does not publish or provision.' in footer
    assert 'Approve Inventory Review' not in footer
    for action, status in (
        (plan_routes.inventory_publication_review, 400),
        (plan_routes.inventory_publication_decision, 403),
    ):
        with app.test_request_context(method='POST', data=payload):
            with pytest.raises(HTTPException) as denied:
                unwrap(action)(11)
            assert denied.value.code == status
    assert calls == [{'connection': conn, 'pod_cidr': payload['pod_cidr'], 'service_cidr': payload['service_cidr']}] * 2


def test_inventory_review_http_does_not_accept_provider_or_actor_overrides(monkeypatch):
    from inspect import unwrap

    import pytest
    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import plan_routes

    app = create_app('testing')
    connection = SimpleNamespace(id=3)
    intent = object()
    calls = []
    monkeypatch.setattr(plan_routes, '_inventory_review_connection', lambda connection_id, **kw: connection)
    monkeypatch.setattr(plan_routes, 'current_user', SimpleNamespace(id=9))
    monkeypatch.setattr(plan_routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(plan_routes, 'has_recent_kaori_admission', lambda *a, **kw: True)
    monkeypatch.setattr(plan_routes, 'validate_csrf', lambda value: None)
    monkeypatch.setattr(plan_routes, '_inventory_review_intent', lambda *args: intent)
    monkeypatch.setattr(plan_routes, 'record_inventory_review_request', lambda *args, **kwargs: calls.append(kwargs))
    monkeypatch.setattr(plan_routes, 'queue_transient_feedback', lambda **kwargs: None)
    monkeypatch.setattr(plan_routes, 'url_for', lambda *args, **kwargs: '/inventory-review')
    handler = unwrap(plan_routes.inventory_publication_review)
    fields = {
        'csrf_token': 'test',
        'action': 'request',
        'pod_cidr': '10.233.64.0/18',
        'service_cidr': '10.233.0.0/18',
        'snapshot': 'a' * 64,
    }
    for override in ({'provider_id': '2'}, {'actor_id': '1'}, {'token': 'never'}, {'publish': 'true'}):
        with app.test_request_context(method='POST', data={**fields, **override}):
            with pytest.raises(HTTPException) as denial:
                handler(3)
            assert denial.value.code == 400
    assert calls == []
    with app.test_request_context(method='POST', data=fields):
        assert handler(3).status_code == 303
    assert calls == [{'actor_id': 9, 'expected_snapshot': 'a' * 64}]


def test_inventory_request_modal_keeps_response_inline_and_writer_transaction_clean(monkeypatch):
    from inspect import unwrap

    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import scoped_session, sessionmaker

    from app.infrastructure_automation import plan_routes

    app = create_app('testing')
    engine = create_engine('sqlite://')
    session = scoped_session(sessionmaker(bind=engine))
    app.teardown_appcontext(lambda error: session.remove())
    monkeypatch.setattr(plan_routes, 'db', SimpleNamespace(session=session))

    class ReloadingActor:
        @property
        def id(self):
            # Accessing the expired ORM actor can reload it after rollback.
            plan_routes.db.session.execute(text('SELECT 1'))
            return 9

    def record(intent, *, actor_id, expected_snapshot):
        assert not plan_routes.db.session().in_transaction()
        assert actor_id == 9
        assert expected_snapshot == 'a' * 64

    def deny(*args, **kwargs):
        raise plan_routes.InventoryPublicationReviewDenied('internal detail')

    monkeypatch.setattr(plan_routes, 'current_user', ReloadingActor())
    monkeypatch.setattr(plan_routes, '_inventory_review_connection', lambda connection_id, **kw: SimpleNamespace(id=3))
    monkeypatch.setattr(plan_routes, '_inventory_review_intent', lambda *args: object())
    monkeypatch.setattr(plan_routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(plan_routes, 'has_recent_kaori_admission', lambda *a, **kw: True)
    monkeypatch.setattr(plan_routes, 'validate_csrf', lambda value: None)
    monkeypatch.setattr(plan_routes, 'record_inventory_review_request', record)
    handler = unwrap(plan_routes.inventory_publication_review)
    payload = {
        'action': 'request',
        'csrf_token': 'test',
        'pod_cidr': '10.233.64.0/18',
        'service_cidr': '10.233.0.0/18',
        'snapshot': 'a' * 64,
    }
    headers = {'HX-Request': 'true', 'HX-Target': 'automation-inventory-request-3'}
    with app.test_request_context(method='POST', data=payload, headers=headers):
        success = handler(3)
        assert 'Inventory review requested' in success
        assert 'id="automation-inventory-request-3"' in success
    monkeypatch.setattr(plan_routes, 'record_inventory_review_request', deny)
    with app.test_request_context(method='POST', data=payload, headers=headers):
        failure = handler(3)
        assert 'Inventory review request not recorded' in failure
        assert 'id="automation-inventory-request-3"' in failure
        assert 'internal detail' not in failure
        assert 'Recheck the configuration and OpenBao scope, then retry.' in failure
    monkeypatch.setattr(plan_routes, 'queue_transient_feedback', lambda **kwargs: None)
    with app.test_request_context(method='POST', data=payload):
        fallback = handler(3)
        assert fallback.status_code == 303
        assert 'tab=inventory' in fallback.location and 'connection_id=3' in fallback.location
        assert 'inventory-preview' not in fallback.location


def test_inventory_review_locks_user_without_locking_optional_joined_role(monkeypatch):
    from app.infrastructure_automation.kubernetes import inventory_publication_audit as audit

    actor = SimpleNamespace(is_active=True)
    calls = []

    def get(model, actor_id, **kwargs):
        calls.append((model, actor_id, kwargs))
        return actor

    monkeypatch.setattr(audit, 'lock_explicit_permissions', lambda *args: True)
    monkeypatch.setattr(audit, 'db', SimpleNamespace(session=SimpleNamespace(get=get)))
    assert audit._current_actor(9) is actor
    assert calls == [(audit.User, 9, {'with_for_update': {'of': audit.User}, 'populate_existing': True})]


def test_inventory_decision_http_cannot_commit_without_protected_reviewer(monkeypatch):
    from inspect import unwrap

    import pytest
    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import plan_routes
    from app.infrastructure_automation.kubernetes import inventory_publication_audit as audit

    app = create_app('testing')
    token = 'a' * 64
    actor = SimpleNamespace(id=9, auth_source='database', is_super_admin=False)
    monkeypatch.setattr(plan_routes, '_inventory_review_connection', lambda connection_id: SimpleNamespace(id=3))
    monkeypatch.setattr(plan_routes, 'current_user', actor)
    monkeypatch.setattr(plan_routes, 'validate_csrf', lambda value: None)

    def forbidden(*args, **kwargs):
        pytest.fail('The ordinary web decision route must not obtain or commit reviewer authority.')

    monkeypatch.setattr(plan_routes, 'record_inventory_review_decision', forbidden, raising=False)
    monkeypatch.setattr(audit, 'record_inventory_review_decision', forbidden)
    monkeypatch.setattr(plan_routes, 'pending_inventory_review_inputs', forbidden)
    monkeypatch.setattr(plan_routes, '_inventory_review_intent', forbidden)
    handler = unwrap(plan_routes.inventory_publication_decision)
    fields = {'csrf_token': 'test', 'review_request': token}
    with app.test_request_context(method='POST', data=fields):
        with pytest.raises(HTTPException) as denial:
            handler(3)
        assert denial.value.code == 403
    actor.is_super_admin = True
    for extra in ({'pod_cidr': '10.1.0.0/16'}, {'proof': 'x' * 43}, {'actor_id': '9'}):
        with app.test_request_context(method='POST', data={**fields, **extra}):
            with pytest.raises(HTTPException) as denial:
                handler(3)
            assert denial.value.code == 400
    for fingerprint in (token, 'b' * 64):
        with app.test_request_context(method='POST', data={**fields, 'review_request': fingerprint}):
            with pytest.raises(HTTPException) as denial:
                handler(3)
            assert denial.value.code == 409
            assert 'protected reviewer' in denial.value.description


def test_inventory_publication_status_modal_is_evidence_only(monkeypatch):
    from inspect import unwrap

    from app.infrastructure_automation import plan_routes

    app = create_app('testing')
    connection = SimpleNamespace(id=11)
    intent = object()
    monkeypatch.setattr(plan_routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(plan_routes, 'current_user', SimpleNamespace(id=9))
    monkeypatch.setattr(plan_routes, 'get_enrollment_connection', lambda connection_id: connection)
    monkeypatch.setattr(plan_routes, 'is_source_only_inventory_preparation', lambda selected: selected is connection)
    monkeypatch.setattr(
        plan_routes,
        'inventory_review_status_inputs',
        lambda connection_id, *, viewer_id: (12, '10.233.64.0/18', '10.233.0.0/18'),
        raising=False,
    )
    monkeypatch.setattr(plan_routes, '_inventory_review_intent', lambda *args: intent)
    monkeypatch.setattr(
        plan_routes,
        'inventory_review_status',
        lambda selected, *, viewer_id, expected_event_id: (
            'reviewed' if (selected, viewer_id, expected_event_id) == (intent, 9, 12) else 'changed'
        ),
    )
    monkeypatch.setattr(
        plan_routes,
        'committed_inventory_receipt_review',
        lambda selected: SimpleNamespace(state='not_recorded', parser_verified=False),
        raising=False,
    )
    monkeypatch.setattr(plan_routes, '_current_publish_fingerprint', lambda *args: 'a' * 64)
    monkeypatch.setattr(plan_routes.inventory_publication_handoff, 'for_review', lambda **kwargs: None)
    assert hasattr(plan_routes, 'inventory_publication_status')
    handler = unwrap(plan_routes.inventory_publication_status)
    assert 'POST' not in next(
        rule.methods for rule in app.url_map.iter_rules() if rule.endpoint.endswith('.inventory_publication_status')
    )
    headers = {'HX-Request': 'true', 'HX-Target': 'automation-inventory-publication-status-content-11'}
    with app.test_request_context(headers=headers):
        html = handler(11)
    assert html.count('data-kaori-publication-status-row') == 3
    assert html.count('bg-kaori-soft text-kaori-primary') == 3
    assert 'Inventory review' in html and 'Reviewed' in html
    assert 'Inventory publication' in html and 'Publisher setup required' in html
    assert 'Ansible verification' in html and 'Waiting for publication' in html
    assert html.index('Inventory review') < html.index('Inventory publication') < html.index('Ansible verification')
    assert '<form' not in html and 'hx-post' not in html
    assert '10.233.' not in html


@pytest.mark.parametrize(
    (
        'receipt_state',
        'parser_verified',
        'publish_review_id',
        'parser_fingerprint',
        'expected_badge',
        'expected_action',
    ),
    [
        ('not_recorded', False, 15, None, 'Ready to publish', 'Publish Inventory'),
        ('parser_unchecked', False, None, 'a' * 64, 'Pending', 'Verify Ansible Inventory'),
        ('historical_aligned', True, None, None, 'Verified', None),
        ('not_recorded', True, None, None, 'Waiting for publication', None),
    ],
)
def test_publication_status_separates_openbao_receipt_and_parser_evidence(
    receipt_state, parser_verified, publish_review_id, parser_fingerprint, expected_badge, expected_action
):
    app = create_app('testing')
    with app.test_request_context():
        html = render_template(
            'infrastructure_automation/_inventory_publication_status.html',
            connection_id=11,
            review_status='reviewed',
            receipt_state=receipt_state,
            parser_verified=parser_verified,
            publish_review_id=publish_review_id,
            parser_fingerprint=parser_fingerprint,
            reviewed_snapshot_needs_publish=receipt_state == 'not_recorded',
        )
    assert html.count('data-kaori-publication-status-row') == 3
    assert expected_badge in html
    if expected_action:
        assert expected_action in html
    else:
        assert '<form' not in html
    assert 'Inventory Ready' not in html


def test_reviewed_inventory_opens_read_only_publication_status():
    app = create_app('testing')
    with app.test_request_context():
        context = dict(connection_id=11, inventory_check_modal=True, preview={'control_planes': 1, 'workers': 2})
        template = 'infrastructure_automation/_inventory_check_content.html'
        reviewed = render_template(template, review_status='reviewed', **context)
        pending = render_template(template, review_status='pending', **context)
    assert 'Open Publication Status' in reviewed
    assert 'data-kaori-dialog-transition' in reviewed
    assert 'hx-target="#automation-inventory-publication-status-content-11"' in reviewed
    assert 'hx-get=' in reviewed
    assert '>Publish Inventory<' not in reviewed
    assert 'Open Publication Status' not in pending


def test_immutable_canonical_review_route_requires_bound_session_and_explicit_decision(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from inspect import unwrap
    from unittest.mock import Mock

    import pytest
    from flask import session
    from werkzeug.exceptions import HTTPException

    from app.access.authentication.action_proof import InventoryDecisionProofBinding
    from app.infrastructure_automation import plan_routes
    from app.infrastructure_automation.kubernetes.inventory_review_confirmation import (
        CANONICAL_REVIEW_AUTHORITY,
        CanonicalInventoryReviewAuthority,
        InventoryReviewSnapshot,
    )
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent

    application = create_app('testing')
    token = 'b' * 64
    actor = SimpleNamespace(id=11, auth_source='database', is_super_admin=True, auth_session_version=7)
    intent = LocalInventoryStoreIntent(3, 1, 'fixture-cluster', 'kaori-automation', '10.0.0.0/16', '10.1.0.0/16')
    observation = (
        InventoryDecisionProofBinding(11, 7, 'a' * 64),
        datetime.now(UTC) + timedelta(minutes=5),
        InventoryReviewSnapshot('e' * 64, 1, 2),
    )
    observer, deliver = Mock(return_value=observation), Mock()
    authority = CanonicalInventoryReviewAuthority(intent, 11, 19, token, observer, deliver, Mock())
    application.extensions[CANONICAL_REVIEW_AUTHORITY] = authority
    monkeypatch.setattr(plan_routes, '_inventory_review_connection', lambda _: SimpleNamespace(id=3))
    monkeypatch.setattr(plan_routes, 'current_user', actor)
    monkeypatch.setattr(plan_routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(plan_routes, 'validate_csrf', lambda _: None)
    confirm = Mock(return_value='q' * 43)
    monkeypatch.setattr(CanonicalInventoryReviewAuthority, 'confirm', confirm)
    monkeypatch.setattr(plan_routes, 'render_template', lambda template, **fields: {'template': template, **fields})
    invoke = unwrap(plan_routes.inventory_publication_decision)
    fields = {'csrf_token': 'fixture-csrf', 'review_request': token, 'request_event': '19'}
    conf = {**fields, 'action': 'confirm', 'password': 'fixture', 'totp_code': '123456'}
    approval = {**fields, 'action': 'approve', 'proof': 'q' * 43}

    def request_data(data, *, generation=7, origin='https://localhost:5443'):
        with application.test_request_context(
            method='POST', data=data, base_url='https://localhost:5443', headers={'Origin': origin}
        ):
            session.update(_user_id=f'11:{generation}', _fresh=True, auth_source='database')
            return invoke(3)

    with pytest.raises(HTTPException) as denied:
        request_data(conf, generation=6)
    assert denied.value.code == 403
    with pytest.raises(HTTPException) as denied:
        request_data(conf, origin='https://foreign.invalid')
    assert denied.value.code == 403
    with pytest.raises(HTTPException) as denied:
        request_data({**conf, 'checker_id': '11'})
    assert denied.value.code == 400
    confirm.assert_not_called()
    deliver.assert_not_called()

    with application.test_request_context():
        result = request_data(conf)
    assert result['canonical_review'] is True and result['canonical_proof'] == 'q' * 43
    confirm.assert_called_once()
    deliver.assert_not_called()
    from flask import render_template as render

    with application.test_request_context():
        before = render(result['template'], **(result | {'canonical_proof': None}))
        after = render(result['template'], **result)
        assert 'Confirm Identity' in before and 'Approve Inventory Review' not in before
        assert 'Approve Inventory Review' in after and 'name="password"' not in after
        assert 'name="proof"' in after and 'name="proof"' not in before
    result = request_data(approval)
    assert result['canonical_outcome'] == 'Review approved. Inventory has not been published.'
    deliver.assert_called_once_with(
        checker_id=11, session_generation=7, request_event_id=19, expected_request=token, proof_handle='q' * 43
    )


@pytest.mark.parametrize(
    'allowed,state,fingerprint,expected_details',
    [
        (True, 'historical_aligned', 'a' * 64, True),
        (True, 'parser_unchecked', 'b' * 64, True),
        (True, 'not_recorded', None, False),
        (False, 'historical_aligned', 'a' * 64, False),
    ],
)
def test_inventory_receipt_details_keep_summary_compact_and_permission_scoped(
    allowed, state, fingerprint, expected_details
):
    app = create_app('testing')
    details = dict(
        can_inventory=allowed,
        connection=SimpleNamespace(id=11, name='Fixture'),
        inventory_store=dict(
            state=state,
            fingerprint=fingerprint,
            provider_label='OpenBao',
            parser_verified=state == 'historical_aligned',
            observed_at='2026-12-25T09:35:00Z',
            description='Historical fixture description',
        ),
    )
    with app.test_request_context():
        html = render_template('infrastructure_automation/_inventory_receipt_evidence.html', details=details)
    assert ('aria-label="View provider inventory receipt details"' in html) is expected_details
    assert 'View Details' not in html
    assert ('<dialog' in html) is expected_details
    if expected_details:
        summary, modal = html.split('<dialog', 1)
        assert 'Historical fixture description' not in summary
        assert '2026-12-25T09:35:00Z' not in summary
        assert fingerprint not in summary
        assert 'data-dialog-target="automation-inventory-receipt-11"' in summary
        assert 'id="automation-inventory-receipt-11"' in modal
        if state == 'historical_aligned':
            assert 'Provider readback and Ansible parser matched the saved inventory.' in modal
            assert 'Historical fixture description' not in modal
        else:
            assert 'Historical fixture description' in modal
        assert fingerprint in modal
        assert 'Readback SHA-256' in modal
        assert 'data-kaori-dialog-open' in summary
        assert 'chevron-right' in summary
        assert '2026-12-25T09:35:00Z' in modal
        assert 'Remote currentness, SSH trust and execution authority remain unverified.' in modal
        assert 'data-kaori-dialog-close' in modal
    else:
        assert 'Historical fixture description' not in html
        assert '2026-12-25T09:35:00Z' not in html
        assert 'OpenBao' not in html


def test_issuer_setup_modal_groups_review_and_receipt_and_reflects_current_evidence():
    app = create_app('testing')
    template = 'infrastructure_automation/_issuer_setup_review.html'
    source = (ROOT / 'app/templates/infrastructure_automation/_lifecycle_workspace.html').read_text()
    assert 'data-kaori-issuer-setup-panel' in source
    with app.test_request_context():
        setup = {
            'state': 'approved',
            'receipt_verified': True,
            'can_verify': True,
            'deployment_ref': 'a' * 64,
            'revision': 2,
            'expires_at': '2026-12-26T10:14:53+00:00',
        }
        html = render_template(template, setup=setup, connection_id=2)
        assert 'Signed evidence is available.' in html
        assert 'still needs to sign' not in html
        assert 'Verify Receipt and Notify Requester' in html
        assert 'data-kaori-issuer-review-form' in html
        assert 'name="action" value="verify"' in html
        assert 'data-kaori-issuer-review-status' in html


def test_issuer_enrollment_page_uses_standard_hero_and_structured_grant_rows():
    source = (ROOT / 'app/templates/secrets_pki/issuer_preparation.html').read_text()
    hero = source.split('page_hero.shell_classes()', 1)[1].split('</section>', 1)[0]
    assert 'page_hero.context_card' in hero
    assert 'Back to Kubespray' in hero
    assert 'data-kaori-issuer-enrollment-panel' in source
    assert 'data-kaori-issuer-role-row' in source
    assert 'data-kaori-issuer-grant-record' in source
    assert 'Request Owner Grant' in source
    assert 'Request Checker Grant' in source
    assert 'Request Revoker Grant' in source
    assert source.count('type="file"') == 0


def test_verified_issuer_review_places_status_and_enrollment_action_in_one_row():
    app = create_app('testing')
    template = 'infrastructure_automation/_issuer_setup_review.html'
    setup = {
        'state': 'verified',
        'receipt_verified': True,
        'enrollment_entry_available': True,
        'deployment_ref': 'a' * 64,
    }
    with app.test_request_context():
        html = render_template(template, setup=setup, connection_id=2)
        assert 'data-kaori-issuer-review-summary' in html
        assert 'data-kaori-issuer-enrollment-action' in html
        assert 'Approval does not sign a receipt' not in html
        assert 'Review the independent approval for issuer setup.' in html
        assert 'Enrollment and Run remain separate.' in html
        assert html.count('Continue to Issuer Enrollment') == 1


def test_issuer_enrollment_omits_redundant_intro_but_retains_accessible_panel():
    source = (ROOT / 'app/templates/secrets_pki/issuer_preparation.html').read_text()
    assert 'Manage independently reviewed access grants and deployment evidence.' not in source
    assert "section_intro.render('Issuer enrollment'" not in source
    assert 'aria-label="Enrollment &amp; Access"' in source


def test_lifecycle_review_sections_share_readiness_card_layout_and_contextual_actions():
    source = (ROOT / 'app/templates/infrastructure_automation/_lifecycle_workspace.html').read_text()
    controls = (ROOT / 'app/templates/infrastructure_automation/_preflight_prerequisite_controls.html').read_text()
    assert '_preflight_prerequisite_controls.html' in source
    pilot = (ROOT / 'app/templates/infrastructure_automation/_pilot_access_progress.html').read_text()
    assert 'data-kaori-readiness-evidence-list' in source
    assert 'data-kaori-readiness-evidence-card' in source
    assert "operational_callout.render('Preflight Prerequisites'" in controls
    assert "tone='warning', variant='semantic'" in source
    assert 'data-kaori-preflight-heading' in controls
    assert 'Check committed evidence without connecting to hosts.' in controls
    assert 'data-lucide="clipboard-check"' in source
    assert 'Access Checker' in pilot and 'Runtime Preparation' in pilot
    assert 'data-kaori-host-access-reference-action' in pilot
    assert 'table_ui.action_classes()' in pilot


def test_issuer_enrollment_uses_hero_metadata_and_structured_custody_guide():
    source = (ROOT / 'app/templates/secrets_pki/issuer_preparation.html').read_text()
    assert 'page_hero.metadata_row_classes()' in source
    assert source.count('page_hero.meta_label(') >= 3
    assert 'data-kaori-issuer-custody-guide' in source
    assert 'data-kaori-issuer-lifecycle-summary' in source
    assert 'operational_callout.render' in source
    assert 'root.pub' in source and 'custody-<challenge_sha256>.json' in source


def test_issuer_custody_is_a_separate_standard_section_after_enrollment():
    source = (ROOT / 'app/templates/secrets_pki/issuer_preparation.html').read_text()
    panel = source.index('data-kaori-issuer-enrollment-panel')
    intro = source.index("section_intro.render('Key & Evidence Custody'")
    custody = source.index('data-kaori-issuer-custody-guide')
    assert panel < intro < custody
    assert '</section>' in source[panel:intro]
    assert 'data-kaori-issuer-custody-records' in source[custody:]
    assert 'data-kaori-issuer-public-file-registry' in source[custody:]
    assert 'Read-Only Directory' in source[custody:]
    assert 'Public Verification Files' in source[custody:]
    assert 'data-kaori-issuer-roles-header' in source[panel:intro]
    assert 'aria-label="Scoped issuer roles"' in source[panel:intro]


def test_issuer_custody_guide_is_permanent_and_has_readable_file_rows():
    source = (ROOT / 'app/templates/secrets_pki/issuer_preparation.html').read_text()
    start = source.index('data-kaori-issuer-custody-guide')
    opening_tag = source[source.rfind('<', 0, start) : start]
    assert opening_tag.startswith('<section')
    assert 'aria-labelledby="issuer-custody-heading"' in source
    assert 'data-kaori-issuer-custody-file' in source
    assert 'data-kaori-issuer-key-custody' in source


def test_readiness_gate_and_evidence_use_single_panel_detail_modals():
    source = (ROOT / 'app/templates/infrastructure_automation/_lifecycle_workspace.html').read_text()
    controller = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    assert 'data-kaori-readiness-result-panel' in source
    assert 'divide-y divide-outline-subtle' in source.split('data-kaori-readiness-result-panel', 1)[0][-180:]
    # The Remote Preflight body is a separately included partial.
    remote_panel = (ROOT / 'app/templates/infrastructure_automation/_remote_preflight_review_panel.html').read_text()
    assert source.count('data-kaori-evidence-detail-panel') == 2
    assert '{% include "infrastructure_automation/_remote_preflight_review_panel.html" %}' in source
    assert remote_panel.count('data-kaori-evidence-detail-panel') == 1
    for modal in ('automation-evidence-source', 'automation-evidence-remote', 'automation-evidence-plan'):
        assert modal in source
    assert 'id="kubespray-plan-review"' in source
    assert "window.location.hash === '#kubespray-plan-review'" in controller
    assert 'dialog#automation-evidence-plan[data-kaori-native-dialog]' in controller


def test_access_registry_paginates_and_filters_without_changing_pilot_totals():
    from app.infrastructure_automation.pilot_access_progress import project_pilot_access_registry

    rows = [
        {
            'name': f'node-{i:02d}',
            'role': 'control_plane' if i == 0 else 'worker',
            'reference': 'Recorded' if i % 2 == 0 else 'Not Recorded',
            'local_grant': 'Reference Required',
            'remote_grant': 'Reference Required',
            'trust': 'Reference Required',
        }
        for i in range(37)
    ]
    original = {'rows': rows, 'reference_count': 19, 'execution_authorized': False}
    projection = project_pilot_access_registry(original, page=2, per_page=10, query='node', role_filter='worker')
    assert len(projection['rows']) == 10
    assert projection['pagination']['total_items'] == 36
    assert projection['pagination']['start_item'] == 11
    assert projection['host_count'] == 37
    assert projection['reference_count'] == 19
    assert projection['execution_authorized'] is False
    assert 'link_host_id' not in projection['rows'][0]
    assert original['rows'] == rows
    filtered = project_pilot_access_registry(original, reference_filter='not_recorded')
    assert filtered['pagination']['total_items'] == 18
    assert all(row['reference'] == 'Not Recorded' for row in filtered['rows'])


def test_pilot_access_registry_uses_canonical_filter_page_and_manage_column():
    source = (ROOT / 'app/templates/infrastructure_automation/_pilot_access_progress.html').read_text()
    assert 'registry_ui.filter_form' in source
    assert 'registry_ui.footer' in source
    assert 'registry_ui.clear_filters_link' in source
    assert 'name="access_role"' in source
    assert 'name="access_reference"' in source
    assert 'access_q' in source
    assert '>Manage</th>' in source
    assert 'data-kaori-dialog-open' in source


@pytest.mark.parametrize('can_cancel', (False, True))
def test_issuer_roles_integrate_records_and_suppress_unexpired_duplicate_requests(can_cancel):
    from types import SimpleNamespace

    from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(ROOT / 'app/templates'),
            ]
        ),
        autoescape=True,
    )
    env.globals['url_for'] = lambda endpoint, **kwargs: '/' + endpoint
    env.filters['environment_name'] = lambda value, **_kwargs: value
    grants = [
        {
            'id': 'x',
            'principal': 1,
            'principal_label': 'owner-fixture',
            'permission': 'Owner',
            'state': 'active',
            'display_state': 'active',
            'blocks_request': True,
            'revision': 2,
            'expires_label': '26 Dec 2026 10:14 UTC',
            'approve': False,
        },
        {
            'id': 'y',
            'cancel': can_cancel,
            'principal': 2,
            'principal_label': 'checker-fixture',
            'permission': 'Checker',
            'state': 'draft',
            'display_state': 'draft',
            'blocks_request': True,
            'revision': 1,
            'expires_label': '26 Dec 2026 10:14 UTC',
            'approve': not can_cancel,
        },
    ]
    # A prior expired record must appear below the current role record regardless of storage order.
    grants.insert(
        0,
        {
            **grants[0],
            'id': 'old',
            'principal_label': 'owner-history-fixture',
            'display_state': 'expired',
            'blocks_request': False,
        },
    )
    html = env.get_template('secrets_pki/issuer_preparation.html').render(
        projection={
            'admin': True,
            'owner': True,
            'checker': False,
            'revoker': False,
            'state': 'not_recorded',
            'revision': 0,
            'grants': grants,
            'challenge': None,
        },
        deployment_ref='a' * 64,
        form=SimpleNamespace(csrf_token='csrf-fixture'),
        fresh=True,
        secure=True,
    )
    assert 'Request Owner Grant' not in html
    assert 'Request Checker Grant' not in html
    assert 'Request Revoker Grant' in html
    assert html.count('Approve Scoped Grant') == (0 if can_cancel else 1)
    assert html.count('Cancel Draft') == (1 if can_cancel else 0)
    assert ('name="operation" value="grant_cancel"' in html) is can_cancel
    assert 'owner-fixture' in html and 'checker-fixture' in html
    assert html.index('owner-fixture') < html.index('owner-history-fixture')
    assert 'data-kaori-issuer-grant-actions' in html
    assert html.index('checker-fixture') < html.index('data-kaori-issuer-grant-actions')
    assert 'Transient Inspection Token' in html
    assert 'development qualification' in html.lower()
    assert 'data-kaori-issuer-challenge-form' in html
    assert 'data-kaori-issuer-challenge-fields' in html
    assert 'sm:flex-row sm:items-end' in html
    assert 'aria-describedby="issuer-inspection-help"' in html
    assert 'type="password"' in html
    assert 'Read-only Token' in html
    assert 'Never use a root token' in html or 'never use a root token' in html


def test_issuer_possession_statement_has_compact_copyable_evidence():
    from html import unescape
    from re import search

    from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(ROOT / 'app/templates'),
            ]
        ),
        autoescape=True,
    )
    env.globals['url_for'] = lambda endpoint, **kwargs: '/' + endpoint
    env.filters['environment_name'] = lambda value, **_kwargs: value
    statement = '{"algorithm":"ed25519","challenge_sha256":"' + 'a' * 64 + '"}'
    html = env.get_template('secrets_pki/issuer_preparation.html').render(
        projection={
            'admin': True,
            'owner': True,
            'checker': False,
            'revoker': False,
            'state': 'draft',
            'revision': 1,
            'grants': [],
            'challenge': {
                'digest': 'a' * 64,
                'statement': statement,
                'expires': datetime(2026, 12, 25, 14, 25, tzinfo=UTC),
            },
        },
        deployment_ref='a' * 64,
        form=SimpleNamespace(csrf_token='csrf-fixture'),
        fresh=True,
        secure=True,
    )
    assert 'data-kaori-issuer-possession-card' in html
    assert 'Copy Statement' in html
    assert '25 Dec 2026 14:25 UTC' in html
    assert '<textarea' not in html
    copied = search(r'data-kaori-copy-source[^>]*>(.*?)</code>', html)
    assert copied and unescape(copied.group(1)) == statement


def test_host_credential_manage_dialog_keeps_draft_actions_scoped():
    import re

    app = create_app('testing')
    with app.test_request_context():
        rows = [
            dict(
                name='pilot-a',
                role='control_plane',
                reference='Recorded',
                local_grant='No Current Record',
                remote_grant='Draft Recorded',
                trust='No Record',
                host_id='11111111-1111-4111-8111-111111111111',
                draft_guard='test-guard',
            ),
            dict(
                name='pilot-b',
                role='worker',
                reference='Recorded',
                local_grant='Draft Recorded',
                remote_grant='Draft Recorded',
                trust='No Record',
            ),
        ]
        html = render_template(
            'infrastructure_automation/_pilot_access_progress.html',
            details=dict(connection=dict(id=2), pilot_access=dict(reference_count=2, rows=rows)),
        )
        table = html.split('</table>', 1)[0]
        triggers = re.findall(r'data-kaori-host-credential-manage\s+data-dialog-target="([^"]+)"', table)
        assert len(triggers) == 2
        assert '/credential-draft' not in table
        dialogs = {target: html.split(f'<dialog id="{target}"', 1)[1].split('</dialog>', 1)[0] for target in triggers}
        assert all('data-kaori-host-credential-panel' in dialog for dialog in dialogs.values())
        first = dialogs[triggers[0]]
        assert first.count('/credential-draft') == 1
        assert 'name="operation" value="local"' in first
        assert 'name="guard" value="test-guard"' in first
        assert 'name="csrf_token"' in first
        assert '11111111-1111-4111-8111-111111111111/credential-draft' in first
        second = dialogs[triggers[1]]
        assert '<form' not in second
        assert 'Draft Recorded' in second


def test_issuer_review_compact_error_and_next_action_are_separate():
    app = create_app('testing')
    with app.test_request_context():
        html = render_template(
            'infrastructure_automation/_issuer_setup_review.html',
            setup={
                'state': 'approved',
                'receipt_verified': False,
                'can_verify': True,
                'deployment_ref': 'a' * 64,
                'revision': 2,
                'expires_at': '2026-12-27T21:23:00+00:00',
                'message': 'Receipt not verified; requester not notified.',
            },
            connection_id=2,
        )
        assert 'Receipt not verified; requester not notified.' in html
        assert 'Install the signed receipt before verification.' in html
        assert (
            'data-kaori-issuer-review-callout' in html and 'role="alert"' in html and 'bg-status-warning-soft' in html
        )
        assert 'Verify Receipt and Notify Requester' in html
        assert 'name="action" value="verify"' in html
        assert 'The deployment operator must sign and install' not in html


def test_approved_issuer_review_uses_full_width_semantic_info_and_separate_action():
    app = create_app('testing')
    with app.test_request_context():
        setup = {
            'state': 'approved',
            'receipt_verified': False,
            'can_verify': False,
            'deployment_ref': 'a' * 64,
            'revision': 2,
        }
        html = render_template('infrastructure_automation/_issuer_setup_review.html', setup=setup, connection_id=2)
        assert 'data-kaori-issuer-review-callout' in html and 'bg-status-info-soft' in html
        assert 'Next Step: Signed Receipt' in html and 'Install the signed receipt before verification.' in html
        assert 'data-kaori-issuer-review-action-row' not in html
        setup['can_verify'] = True
        checker = render_template('infrastructure_automation/_issuer_setup_review.html', setup=setup, connection_id=2)
        assert checker.index('data-kaori-issuer-review-callout') < checker.index('data-kaori-issuer-review-action-row')
        assert 'sm:justify-end' in checker and 'Verify Receipt and Notify Requester' in checker


def test_host_credential_status_copy_is_compact_and_can_reflow():
    source = (ROOT / 'app/templates/infrastructure_automation/_host_credential_dialog.html').read_text()
    assert 'Independent runtime admission' in source
    assert 'Independent Super Admin review' in source
    assert 'Requires independent runtime admission.' not in source
    assert 'flex-1 basis-40' in source


def test_checker_issuer_approval_has_role_specific_guidance_and_preserves_post_contract():
    from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(ROOT / 'app/templates'),
            ]
        ),
        autoescape=True,
    )
    env.globals['url_for'] = lambda endpoint, **kwargs: '/' + endpoint
    env.filters['environment_name'] = lambda value, **_kwargs: value
    html = env.get_template('secrets_pki/issuer_preparation.html').render(
        projection={
            'admin': True,
            'owner': False,
            'checker': True,
            'revoker': False,
            'state': 'draft',
            'revision': 3,
            'grants': [
                {
                    'id': 'checker',
                    'principal': 2,
                    'principal_label': 'checker-fixture',
                    'permission': 'Checker',
                    'state': 'active',
                    'display_state': 'active',
                    'blocks_request': True,
                    'revision': 3,
                    'expires_label': '27 Dec 2026 21:23 UTC',
                    'approve': False,
                }
            ],
            'challenge': {'digest': 'a' * 64, 'statement': '{}', 'expires': datetime(2026, 12, 27, 22, 28, tzinfo=UTC)},
        },
        deployment_ref='b' * 64,
        form=SimpleNamespace(csrf_token='csrf-fixture'),
        fresh=True,
        secure=True,
    )
    assert 'Independent Issuer Approval' in html
    assert 'Use the Checker inspection token and public signature.' in html
    assert 'Independent Review' in html
    assert 'data-kaori-issuer-approval-fields' in html
    # Both controls need equal, shrinkable widths using the shipped flex utility.
    from re import search

    assert search(r'<div class="min-w-0 flex-1">\s*<label for="inspection-token"', html)
    assert search(r'<div class="min-w-0 flex-1">\s*<input type="hidden" name="challenge"', html)
    assert 'lg:flex-row lg:items-end' in html
    assert 'lg:w-auto' in html
    assert 'name="operation" value="approve"' in html
    assert 'name="challenge" value="' + 'a' * 64 + '"' in html
    assert 'name="inspection_token"' in html and 'type="password"' in html
    assert 'name="signature"' in html and 'Approve Issuer' in html
    assert 'csrf-fixture' in html


def test_issuer_private_key_custody_uses_title_case_and_two_source_rows():
    source = (ROOT / 'app/templates/secrets_pki/issuer_preparation.html').read_text()
    start = source.index('data-kaori-issuer-private-key-registry')
    custody = source[start : source.index('</section>', start)]
    assert 'Private Key Custody' in custody
    assert 'Deployment Signing Key' in custody
    assert 'Issuer Private Key' in custody
    assert 'Deployment Operator' in custody
    assert 'OpenBao Transit' in custody
    assert 'data-kaori-issuer-key-custody' in custody
    assert 'Separate custody' in custody
    assert 'Automatic Verification' in source


def test_issuer_async_feedback_is_full_width_and_separate_from_action_form():
    app = create_app('testing')
    template = 'infrastructure_automation/_issuer_setup_review.html'
    setup = {
        'state': 'approved',
        'receipt_verified': True,
        'can_verify': True,
        'deployment_ref': 'a' * 64,
        'revision': 2,
    }
    with app.test_request_context():
        html = render_template(template, setup=setup, connection_id=2)
        form, feedback = html.split('</form>', 1)
        assert 'data-kaori-issuer-review-error' not in form
        assert 'data-kaori-issuer-confirmation' not in form
        assert 'data-kaori-issuer-review-error-panel' in feedback
        assert 'data-kaori-issuer-confirmation' in feedback
        assert 'bg-status-warning-soft' in feedback
        assert 'Confirm Identity' in feedback
        assert 'w-full' in feedback and 'min-w-0' in feedback
        assert 'hidden' in feedback and 'role="alert"' in feedback
        assert 'name="action" value="verify"' in form
        assert 'Nothing was changed.' in feedback
        request = render_template(template, setup={'state': None, 'can_request': True}, connection_id=2)
        assert 'data-kaori-issuer-review-error-panel' in request
        assert 'data-kaori-issuer-confirmation' not in request


def test_expired_draft_owner_can_request_new_challenge_without_revoking_issuer():
    from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(ROOT / 'app/templates'),
            ]
        ),
        autoescape=True,
    )
    env.globals['url_for'] = lambda endpoint, **kwargs: '/' + endpoint
    env.filters['environment_name'] = lambda value, **_kwargs: value
    projection = {
        'admin': True,
        'owner': True,
        'checker': False,
        'revoker': False,
        'state': 'draft',
        'revision': 5,
        'challenge': None,
        'grants': [
            {
                'id': 'owner',
                'principal': 1,
                'principal_label': 'owner-fixture',
                'permission': 'Owner',
                'state': 'active',
                'display_state': 'active',
                'blocks_request': True,
                'revision': 2,
                'expires_label': '28 Dec 2026 22:35 UTC',
                'approve': False,
            }
        ],
    }
    template = env.get_template('secrets_pki/issuer_preparation.html')
    for eligible in (False, True):
        html = template.render(
            projection={**projection, 'can_reissue': eligible},
            deployment_ref='b' * 64,
            form=SimpleNamespace(csrf_token='csrf-fixture'),
            fresh=True,
            secure=True,
        )
        assert ('Request New Challenge' in html) is eligible
        assert ('name="operation" value="enroll"' in html) is eligible
        assert 'Revoke Issuer Revision' not in html


@pytest.mark.parametrize('stage', ['owner-renewal', 'owner-waiting', 'checker-waiting', 'checker-ready'])
def test_managed_issuer_ui_has_one_action_and_no_tokens_or_copied_proof(stage):
    from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(ROOT / 'app/templates'),
            ]
        ),
        autoescape=True,
    )
    env.globals['url_for'] = lambda endpoint, **kwargs: '/' + endpoint
    env.filters['environment_name'] = lambda value, **_kwargs: value
    owner = stage.startswith('owner')
    ready = stage == 'checker-ready'
    pending = stage != 'owner-renewal'
    role = 'Owner' if owner else 'Checker'
    challenge = (
        {
            'digest': 'a' * 64,
            'statement': 'never-render-this-statement',
            'expires': datetime(2026, 12, 27, 22, 28, tzinfo=UTC),
            'proof_delivered': ready,
        }
        if pending
        else None
    )
    html = env.get_template('secrets_pki/issuer_preparation.html').render(
        projection={
            'managed_workflow': True,
            'managed_controller_state': 'idle',
            'admin': False,
            'owner': owner,
            'checker': not owner,
            'revoker': False,
            'state': 'draft' if pending else 'expired',
            'revision': 3,
            'grants': [
                {
                    'id': role,
                    'principal': 1 if owner else 2,
                    'principal_label': 'fixture',
                    'permission': role,
                    'state': 'active',
                    'display_state': 'active',
                    'blocks_request': True,
                    'revision': 3,
                    'expires_label': '27 Dec 2026 21:23 UTC',
                    'approve': False,
                }
            ],
            'challenge': challenge,
        },
        deployment_ref='b' * 64,
        form=SimpleNamespace(csrf_token='csrf-fixture'),
        fresh=True,
        secure=True,
    )
    assert 'name="inspection_token"' not in html
    assert 'name="signature"' not in html
    assert 'never-render-this-statement' not in html
    assert 'Copy Statement' not in html
    if stage == 'owner-renewal':
        assert 'Request Renewal' in html and 'name="operation" value="enroll"' in html
    elif ready:
        assert 'Evidence Available' in html and 'name="operation" value="approve"' in html
        assert 'Approve Issuer' in html
    else:
        assert 'Preparing Evidence' in html and 'Check Status' in html
        assert 'name="operation" value="approve"' not in html


def test_inventory_maker_return_opens_only_the_exact_inventory_dialog(monkeypatch):
    from inspect import unwrap

    import pytest
    from werkzeug.exceptions import HTTPException

    from app.infrastructure_automation import routes

    app = create_app('testing')
    connection = SimpleNamespace(id=11)
    actor = SimpleNamespace(id=9, has_permission=lambda _: True)
    monkeypatch.setattr(routes, 'current_user', actor)
    monkeypatch.setattr(routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(routes, 'is_source_only_inventory_preparation', lambda selected: selected is connection)
    monkeypatch.setattr(routes, 'login_fresh', lambda: True)
    monkeypatch.setattr(routes, 'has_recent_kaori_admission', lambda *a, **kw: True)
    monkeypatch.setattr(routes, 'build_automation_workspace', lambda **kw: {'details': {'connection': connection}})
    monkeypatch.setattr(routes, 'render_template', lambda name, **values: dict(template=name, **values))
    ref = 'e' * 64
    calls = []
    fallback = {'preview': {'control_planes': 1, 'workers': 2}, 'review_snapshot': 'f' * 64}

    def read(cid, digest, selected, *, fresh):
        calls.append((cid, digest, selected, fresh))
        return fallback

    monkeypatch.setattr(routes, 'preview_for_return', read)
    handler = unwrap(routes.index)
    url = '/?tab=inventory&connection_id=11&inventory_confirm_ref=' + ref
    for suffix in (
        '&tab=plans',
        '&connection_id=12',
        '&inventory_confirm_ref=' + ref,
        '&review_event=4',
        '&runtime_review=1',
        '&preflight_ref=' + ref,
    ):
        with app.test_request_context(url + suffix), pytest.raises(HTTPException) as denied:
            handler()
        assert denied.value.code == 404
    with app.test_request_context(url, headers={'HX-Request': 'true'}), pytest.raises(HTTPException) as denied:
        handler()
    assert denied.value.code == 404 and calls == []
    with app.test_request_context(url):
        response = handler()
        assert response['active_tab'] == 'inventory'
        assert response['inventory_check_fallback'] == fallback
        assert response['template'] == 'infrastructure_automation/index.html'
    assert calls == [(11, ref, actor, True)]
