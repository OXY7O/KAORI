"""#4842: source-evidence posture must never claim operational readiness."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import render_template
from sqlalchemy.exc import SQLAlchemyError

from app import create_app
from app.common.kubespray_contracts import KubesprayReviewContext
from app.infrastructure_automation.kubernetes import committed_preflight
from app.infrastructure_automation.kubernetes.committed_preflight import build_kubespray_preflight
from app.integrations.orchestration.configuration_automation.providers.ansible import preflight as automation_port
from app.integrations.orchestration.configuration_automation.providers.ansible import service as ansible_service
from app.integrations.orchestration.configuration_automation.providers.ansible.service import (
    source_validation_posture,
)
from app.integrations.source_control.source_control.providers.github.public_automation_source import (
    ANSIBLE_CORE_VERSION,
    ANSIBLE_RUNNER_VERSION,
    KUBESPRAY_RELEASE,
    PROFILE_KEY,
    REPOSITORY,
    SOURCE_CANDIDATE_SHA,
)

_PARTIAL = 'integrations/orchestration/configuration_automation/providers/ansible/_detail_validation.html'


def _connection(*, state: str = 'source_checked', **changes):
    meta = {
        'profile_key': PROFILE_KEY,
        'source_repository': REPOSITORY,
        'source_sha': SOURCE_CANDIDATE_SHA,
        'ansible_core_version': ANSIBLE_CORE_VERSION,
        'ansible_runner_version': ANSIBLE_RUNNER_VERSION,
        'kubespray_release': KUBESPRAY_RELEASE,
        'execution_enabled': False,
        'mutation_authorized': False,
        'source_validation': {
            'status': state,
            'repository': REPOSITORY,
            'revision': SOURCE_CANDIDATE_SHA,
            'profile_key': PROFILE_KEY,
            'checked_files': 5,
            'operation_authorized': False,
            'observed_at': '2026-11-15T00:00:00+00:00',
        },
    }
    meta.update(changes)
    return SimpleNamespace(id=12, environment='laboratory', metadata_json=meta)


@pytest.mark.parametrize(
    ('state', 'expected', 'reserved'),
    [('source_checked', 'checked', False), ('blocked', 'blocked', False), ('blocked', 'blocked', True)],
)
def test_provider_service_commits_revalidation_without_enabling_execution(monkeypatch, state, expected, reserved):
    connection = _connection()
    connection.integration_type = 'configuration_automation'
    connection.provider_key = 'ansible'
    connection.readiness_status = 'ready'
    connection.health_status = 'healthy'
    connection.metadata_json['execution_enabled'] = True
    connection.metadata_json['mutation_authorized'] = True
    connection.metadata_json['independent_evidence'] = 'retained'
    proof = dict(connection.metadata_json['source_validation'])
    if state == 'blocked':
        proof = {'status': 'blocked', 'operation_authorized': False, 'checked_files': 0}
    events: list[str] = []
    monkeypatch.setattr(
        ansible_service,
        'db',
        SimpleNamespace(
            session=SimpleNamespace(
                get=lambda *args, **kwargs: events.append('lock') or connection,
                commit=lambda: events.append('commit'),
                rollback=lambda: events.append('rollback'),
            )
        ),
    )

    monkeypatch.setattr(ansible_service, 'has_active_target_claim', lambda key: events.append(key) or reserved)
    ansible_service.commit_source_revalidation(connection, evidence=proof)

    assert events == ['lock', 'kubespray:connection:12', 'commit']
    assert connection.metadata_json['source_validation'] == proof
    assert connection.metadata_json['independent_evidence'] == 'retained'
    assert connection.metadata_json['execution_enabled'] is False
    assert connection.metadata_json['mutation_authorized'] is False
    assert connection.readiness_status == 'validation_required'
    assert connection.health_status is None
    assert source_validation_posture(connection)['source_state'] == expected


def test_provider_service_rolls_back_failed_revalidation_commit(monkeypatch):
    connection = _connection()
    connection.integration_type = 'configuration_automation'
    connection.provider_key = 'ansible'
    events: list[str] = []

    def failed_commit():
        events.append('commit')
        raise SQLAlchemyError('synthetic revalidation commit failure')

    monkeypatch.setattr(
        ansible_service,
        'db',
        SimpleNamespace(
            session=SimpleNamespace(
                get=lambda *args, **kwargs: connection,
                commit=failed_commit,
                rollback=lambda: events.append('rollback'),
            )
        ),
    )

    monkeypatch.setattr(ansible_service, 'has_active_target_claim', lambda key: False)
    with pytest.raises(SQLAlchemyError, match='synthetic revalidation commit failure'):
        ansible_service.commit_source_revalidation(
            connection, evidence={'status': 'blocked', 'operation_authorized': False, 'checked_files': 0}
        )
    assert events == ['commit', 'rollback']


@pytest.mark.parametrize('reason', ['reserved', 'source_changed', 'evidence_changed', 'invalid_proof'])
def test_positive_revalidation_denies_conflicts_without_persistence(monkeypatch, reason):
    connection = _connection()
    locked = _connection()
    locked.integration_type = 'configuration_automation'
    locked.provider_key = 'ansible'
    proof = dict(connection.metadata_json['source_validation'])
    if reason == 'source_changed':
        locked.metadata_json['source_sha'] = '0' * 40
    elif reason == 'evidence_changed':
        locked.metadata_json['source_validation'] = {'status': 'blocked'}
    elif reason == 'invalid_proof':
        proof['revision'] = '0' * 40
    original = dict(locked.metadata_json)
    events = []
    monkeypatch.setattr(
        ansible_service,
        'db',
        SimpleNamespace(
            session=SimpleNamespace(
                get=lambda *args, **kwargs: events.append('lock') or locked,
                commit=lambda: events.append('commit'),
                rollback=lambda: events.append('rollback'),
            )
        ),
    )
    monkeypatch.setattr(ansible_service, 'has_active_target_claim', lambda key: reason == 'reserved')
    with pytest.raises(ansible_service.SourceRevalidationDenied):
        ansible_service.commit_source_revalidation(connection, evidence=proof)
    assert events == ['lock', 'rollback']
    assert locked.metadata_json == original


def test_valid_source_only_is_checked_but_all_operations_blocked():
    result = source_validation_posture(_connection())
    assert result['source_state'] == 'checked'
    assert committed_preflight.build_kubespray_preflight(_connection()).gates[0].state == 'ready'
    assert result['source_label'] == 'Source Checked'
    assert result['source_tone'] == 'normal'
    assert result['checked_files'] == 5
    assert result['runtime_authorized'] is False
    assert result['mutation_authorized'] is False
    assert len(result['capabilities']) == 9
    assert {operation for operation, _ in result['capabilities']} == {
        'Discover',
        'Preflight',
        'Plan',
        'Provision',
        'Verify',
        'Scale',
        'Upgrade',
        'Node Maintenance',
        'Recovery',
    }


@pytest.mark.parametrize('state', ('blocked', 'rejected', 'failed'))
def test_failed_source_readback_is_blocked_not_checked(state):
    result = source_validation_posture(_connection(state=state))
    assert result['source_state'] == 'blocked'
    assert result['source_tone'] == 'critical'
    assert result['checked_files'] == 0
    assert result['observed_at'] is None
    assert result['runtime_authorized'] is False


@pytest.mark.parametrize(
    ('changes', 'expected'),
    [
        ({'source_validation': {}}, 'not_checked'),
        ({'source_validation': None}, 'not_checked'),
        ({'source_validation': 'source_checked'}, 'not_checked'),
        ({'source_sha': '0' * 40}, 'blocked'),
        ({'kubespray_release': 'latest'}, 'blocked'),
        ({'ansible_core_version': '2.20.0'}, 'blocked'),
        ({'source_validation': {'status': 'source_checked'}}, 'blocked'),
    ],
)
def test_missing_or_mismatched_metadata_never_claims_source_checked(changes, expected):
    connection = _connection(**changes)
    result = source_validation_posture(connection)
    assert committed_preflight.build_kubespray_preflight(connection).gates[0].state == 'blocked'
    assert result['source_state'] == expected
    assert result['source_tone'] == ('critical' if expected == 'blocked' else 'unknown')
    assert not result['source_checked']
    assert result['runtime_authorized'] is False


@pytest.mark.parametrize('state', ('source_checked', 'blocked', 'not_checked'))
def test_rendered_validation_status_tracks_committed_evidence(state):
    app = create_app('testing')
    connection = _connection(state=state)
    if state == 'not_checked':
        connection.metadata_json['source_validation'] = None
    status = source_validation_posture(connection)
    preflight = build_kubespray_preflight(connection).presentation()
    review_context: KubesprayReviewContext = {
        'kubespray_preflight': preflight,
        'kubespray_execution_compatibility': {},
        'kubespray_plan_currentness': {},
    }
    with app.test_request_context('/integrations/ansible/connections/12'):
        rendered = render_template(
            _PARTIAL,
            connection=connection,
            source=connection.metadata_json,
            evidence=connection.metadata_json.get('source_validation') or {},
            source_posture=status,
            operation_registry=ansible_service.build_operation_registry(status),
            kubespray_preflight=preflight,
            preflight_registry=ansible_service.build_qualification_registry(review_context, view='preflight'),
        )
    assert status['source_label'] in rendered
    assert 'Operation Eligibility' in rendered
    assert 'Ansible Source Validation' in rendered
    assert 'data-kaori-provider-capability-readiness' in rendered
    assert 'data-kaori-readiness-explanation' not in rendered
    assert rendered.count('data-kaori-capability-gate-decision') == 1
    assert 'Source and host evidence.' in rendered
    assert 'Independent execution approval.' in rendered
    assert (
        'Git validation confirms source integrity and version pins. Runtime, host facts and execution approval require separate evidence.'
        in rendered
    )
    if state == 'source_checked':
        assert (
            'Register existing self-managed non-production Linux hosts, then qualify SSH access and collect host facts.'
            in rendered
        )
        assert 'Existing self-managed non-production Linux hosts only.' in rendered
        assert 'Only existing, non-production self-managed Linux hosts may be qualified.' in rendered
    else:
        assert 'Revalidate the approved Git source.' in rendered
    assert 'data-kaori-ansible-capability-registry' in rendered
    assert 'data-kaori-ansible-validation-content' in rendered
    assert 'data-kaori-tab-variant="content-tabs-server"' in rendered
    assert 'validation_view=preflight' in rendered
    assert 'validation_view=compatibility' in rendered
    assert 'ansible-capability-source-validation' in rendered
    assert rendered.count('data-kaori-ansible-source-verification-evidence') == 1
    assert rendered.count('data-kaori-capability-record>') == 5
    assert 'View More' in rendered
    assert 'name="capability_q"' in rendered
    assert 'capability_per_page' in rendered
    assert 'Kubespray Preflight &amp; Plan Readiness' in rendered
    assert 'Review Evidence' in rendered
    assert 'ansible-preflight-registry' in rendered
    assert rendered.count('data-kaori-ansible-qualification-record>') == 5
    assert ('1/8' if state == 'source_checked' else '0/8') in rendered
    assert '0/2' in rendered
    assert 'Review Gates' in rendered
    assert 'Governance Gates' in rendered
    assert '1/8 Review Gates' not in rendered
    assert '0/2 Governance Gates' not in rendered
    assert 'Next Review Requirement:' not in rendered
    assert 'Execution Blocker:' not in rendered
    assert 'aria-label="Open guide: Capability Registry"' in rendered
    assert 'aria-label="Open guide: Kubespray Preflight &amp; Plan Readiness"' in rendered
    assert 'data-kaori-info-tip-variant="guide"' in rendered
    assert rendered.count('Blocked') >= 9
    assert 'Run Full Validation' in rendered
    assert 'id="ansible-validation-request-status"' in rendered
    assert 'Git source verification · In progress' in rendered
    assert 'hx-target="#ansible-validation-workspace"' in rendered
    assert 'hx-indicator="#ansible-validation-loading"' in rendered
    assert 'data-operational-progress-title="Ansible Source Validation"' in rendered
    assert 'hx-disabled-elt="button"' in rendered
    assert 'hx-post=' in rendered
    assert 'csrf_token' in rendered
    assert 'data-kaori-request-submit' in rendered
    assert 'data-kaori-request-busy' in rendered
    assert 'Validation Running' in rendered
    assert 'data-kaori-ansible-compact-plan' not in rendered
    if state != 'source_checked':
        assert status['checked_files'] == 0
        assert 'data-kaori-ansible-verified-files' in rendered
        assert 'Source Checked' not in rendered


def test_superseded_source_and_toolchain_evidence_are_blocked_together():
    connection = _connection(source_sha='831ab7c114b1c1ba777c08ab79c91415ad8d465d', ansible_core_version='2.19.3')
    connection.metadata_json['source_validation']['revision'] = connection.metadata_json['source_sha']
    posture = source_validation_posture(connection)
    assert posture['source_state'] == 'blocked'
    assert posture['checked_files'] == 0
    assert 'fresh source validation' in posture['source_description']
    assert not posture['runtime_authorized']
    assert not posture['mutation_authorized']
    assert committed_preflight.build_kubespray_preflight(connection).gates[0].state == 'blocked'
    assert connection.metadata_json['source_sha'] == '831ab7c114b1c1ba777c08ab79c91415ad8d465d'


def test_automation_review_port_is_composed_and_fails_closed():
    from unittest.mock import Mock

    from flask import Flask

    from app.common.kubespray_contracts import KubesprayPlanNotQualified
    from app.infrastructure_automation.kubernetes.integration_review import build_ansible_review_context
    from app.infrastructure_automation.kubernetes.plan_dispatch import dispatch_kubespray_plan_review
    from app.infrastructure_automation.target_claims import has_active_target_claim

    app = create_app('testing')
    with app.app_context():
        port = automation_port.require_automation_port()
        assert port.review_context is build_ansible_review_context
        assert port.dispatch_plan_review is dispatch_kubespray_plan_review
        assert port.has_active_target_claim is has_active_target_claim

    with Flask(__name__).app_context():
        connection = _connection()
        with pytest.raises(automation_port.AutomationReviewUnavailable):
            automation_port.committed_automation_review_context(connection)
        with pytest.raises(KubesprayPlanNotQualified):
            automation_port.dispatch_kubespray_plan_review(connection, user_id=7)
        with pytest.raises(ansible_service.SourceRevalidationDenied):
            ansible_service.has_active_target_claim('kubespray:connection:12')

        from flask import current_app

        review = Mock(return_value={'kubespray_preflight': {'state': 'blocked'}})
        dispatch = Mock(return_value=(object(), False))
        claim = Mock(return_value=True)
        current_app.extensions[automation_port.AUTOMATION_REVIEW_EXTENSION] = automation_port.AnsibleAutomationPort(
            review_context=review,
            dispatch_plan_review=dispatch,
            has_active_target_claim=claim,
        )
        assert automation_port.committed_automation_review_context(connection) == review.return_value
        assert automation_port.dispatch_kubespray_plan_review(connection, user_id=7) == dispatch.return_value
        assert ansible_service.has_active_target_claim('kubespray:connection:12') is True
        review.assert_called_once_with(connection)
        dispatch.assert_called_once_with(connection, user_id=7)
        claim.assert_called_once_with('kubespray:connection:12')


def test_operation_registry_filters_and_paginates_committed_eligibility() -> None:
    posture = source_validation_posture(_connection())
    first = ansible_service.build_operation_registry(posture)
    assert first['total_contracts'] == 10
    assert first['pagination']['per_page'] == 5
    assert len(first['rows']) == 5
    second = ansible_service.build_operation_registry(posture, page=2)
    assert len(second['rows']) == 5
    assert first['rows'][0]['status_label'] == 'Source Checked'
    assert all(row['status'] == 'blocked' for row in first['rows'][1:] + second['rows'])
    assert not any(row['execution_authorized'] for row in first['rows'] + second['rows'])
    filtered = ansible_service.build_operation_registry(posture, query='  SSH ', page=99, per_page=999)
    assert filtered['query'] == 'SSH'
    assert filtered['pagination']['page'] == 1
    assert filtered['pagination']['per_page'] == 5
    assert [row['label'] for row in filtered['rows']] == ['Preflight']
    assert ansible_service.build_operation_registry(posture, query='no such capability')['rows'] == []


def test_registry_projects_review_qualification_without_granting_execution() -> None:
    posture = source_validation_posture(_connection())
    context: KubesprayReviewContext = {
        'kubespray_preflight': {'state': 'ready_for_review', 'facts_job_public_id': 'verified-facts'},
        'kubespray_execution_compatibility': {
            'operations': [{'operation': 'plan_review', 'state': 'qualified_for_review', 'reason': 'Review only'}],
        },
        'kubespray_plan_currentness': {'state': 'current_for_review', 'description': 'Current immutable Plan'},
    }
    registry = ansible_service.build_operation_registry(posture, review_context=context, per_page=25)
    rows = {row['key']: row for row in registry['rows']}
    assert rows['preflight']['status_label'] == 'Review Qualified'
    assert rows['plan']['status_label'] == 'Current for Review'
    assert rows['provision']['status'] == 'blocked'
    assert not any(row['execution_authorized'] for row in rows.values())
    blocked = source_validation_posture(_connection(state='blocked'))
    stale = ansible_service.build_operation_registry(blocked, review_context=context, per_page=25)
    assert all(row['status'] == 'blocked' or row['status'] == 'critical' for row in stale['rows'])


def test_qualification_registries_paginate_and_preserve_evidence_boundaries():
    preflight = build_kubespray_preflight(_connection()).presentation()
    context: KubesprayReviewContext = {
        'kubespray_preflight': preflight,
        'kubespray_execution_compatibility': {
            'operations': [
                {'operation': 'plan_review', 'label': 'Plan', 'reason': 'Review only', 'state': 'qualified_for_review'},
                {'operation': 'provision', 'label': 'Provision', 'reason': 'Approval required', 'state': 'blocked'},
            ]
        },
        'kubespray_plan_currentness': {},
    }
    first = ansible_service.build_qualification_registry(context, view='preflight')
    second = ansible_service.build_qualification_registry(context, view='preflight', page=2)
    assert first['pagination']['total_items'] == 10
    assert len(first['rows']) == len(second['rows']) == 5
    assert [row['scope'] for row in second['rows']][-2:] == ['Execution Governance'] * 2
    assert all(row['status'] == 'blocked' for row in second['rows'][-2:])
    filtered = ansible_service.build_qualification_registry(context, view='preflight', query='Execution Governance')
    assert filtered['pagination']['total_items'] == 2
    compatibility = ansible_service.build_qualification_registry(context, view='compatibility')
    assert [row['status_label'] for row in compatibility['rows']] == ['Review Only', 'Blocked']


@pytest.mark.parametrize(
    ('state', 'label'),
    [('source_checked', 'Source Checked'), ('blocked', 'Source Blocked'), ('not_checked', 'Not Checked')],
)
def test_revalidation_response_updates_external_state_without_replacing_tab_controller(state, label):
    from app.platform_operations.notifications.service import create_transient_feedback

    app = create_app('testing')
    connection = _connection(state=state)
    connection.name = 'Kubespray Lab'
    connection.readiness_status = 'validation_required'
    connection.enabled = False
    if state == 'not_checked':
        connection.metadata_json['source_validation'] = None
    posture = source_validation_posture(connection)
    context: KubesprayReviewContext = {
        'kubespray_preflight': build_kubespray_preflight(connection).presentation(),
        'kubespray_execution_compatibility': {},
        'kubespray_plan_currentness': {},
    }
    with app.test_request_context(
        '/integrations/ansible/connections/12/validate-source',
        method='POST',
        headers={'HX-Request': 'true'},
    ):
        rendered = render_template(
            _PARTIAL.replace('_detail_validation.html', '_validation_response.html'),
            connection=connection,
            source=connection.metadata_json,
            source_posture=posture,
            operation_registry=ansible_service.build_operation_registry(posture),
            preflight_registry=ansible_service.build_qualification_registry(context, view='preflight'),
            validation_view='preflight',
            operation_feedback=create_transient_feedback(
                status='success' if state == 'source_checked' else 'warning',
                title='Ansible Source Validation',
                message='Source evidence reviewed. Execution remains blocked.',
            ),
            **context,
        )
    assert 'id="ansible-connection-workspace"' not in rendered
    assert 'id="ansible-validation-workspace"' in rendered
    assert 'id="ansible-validation-tab-badge" hx-swap-oob="innerHTML" class="hidden">' + label in rendered
    assert 'id="ansible-panel-configuration" hx-swap-oob="innerHTML"' in rendered
    assert 'id="ansible-review-plan" hx-swap-oob="innerHTML"' in rendered
    assert rendered.count('data-kaori-ansible-compact-plan') == 1
    assert 'id="ansible-detail-hero"' in rendered
    assert 'hx-swap-oob="outerHTML"' in rendered
    assert 'id="ansible-validation-nav-preflight"' in rendered
    assert 'aria-current="page"' in rendered
    assert rendered.count('hx-swap-oob="beforeend:#operational-toast-stack"') == 1
    assert 'Execution Blocked' in rendered


@pytest.mark.parametrize('view', ('capabilities', 'preflight', 'compatibility'))
@pytest.mark.parametrize('query', ('', 'source'))
def test_ansible_registry_clear_filters_stays_in_header_with_title_guide(view, query):
    app = create_app('testing')
    connection = _connection()
    posture = source_validation_posture(connection)
    context: KubesprayReviewContext = {
        'kubespray_preflight': build_kubespray_preflight(connection).presentation(),
        'kubespray_execution_compatibility': {
            'operations': [
                {
                    'operation': 'plan_review',
                    'label': 'Review-Only Plan',
                    'reason': 'Source required',
                    'state': 'blocked',
                }
            ]
        },
        'kubespray_plan_currentness': {},
    }
    with app.test_request_context('/integrations/ansible/connections/12'):
        if view == 'capabilities':
            rendered = render_template(
                _PARTIAL.replace('_detail_validation.html', '_capability_registry.html'),
                connection=connection,
                source_posture=posture,
                operation_registry=ansible_service.build_operation_registry(posture, query=query),
            )
        else:
            rendered = render_template(
                _PARTIAL.replace('_detail_validation.html', '_qualification_registry.html'),
                connection=connection,
                source=connection.metadata_json,
                registry=ansible_service.build_qualification_registry(context, view=view, query=query),
                view=view,
                **context,
            )
    header, body = rendered.split('</header>', 1)
    assert header.count('data-kaori-info-tip-variant="guide"') == 1
    assert 'data-kaori-table-header-actions' in header
    assert 'htmx-indicator' in header
    assert ('data-kaori-clear-filters' in header) is bool(query)
    assert 'data-kaori-clear-filters' not in body


@pytest.mark.parametrize(
    'preflight_ready,enabled,permission,qualified,allowed',
    [
        (False, True, True, True, False),
        (True, False, True, True, False),
        (True, True, False, True, False),
        (True, True, True, False, False),
        (True, True, True, True, True),
    ],
)
def test_detached_review_plan_preserves_all_submit_gates(preflight_ready, enabled, permission, qualified, allowed):
    app = create_app('testing')
    connection = _connection()
    connection.enabled = enabled
    with app.test_request_context('/integrations/ansible/connections/12'):
        rendered = render_template(
            _PARTIAL.replace('_detail_validation.html', '_review_plan.html'),
            connection=connection,
            kubespray_preflight={'state': 'ready_for_review' if preflight_ready else 'blocked'},
            kubespray_execution_compatibility={
                'operations': [
                    {
                        'operation': 'plan_review',
                        'state': 'qualified_for_review' if qualified else 'blocked',
                        'reason': 'Qualification required.',
                    }
                ]
            },
            kubespray_plan_currentness={},
            can_generate_review_plan=permission and enabled,
        )
    assert '/plan-review' in rendered
    assert 'csrf_token' in rendered
    assert ('disabled aria-disabled="true"' not in rendered) is allowed
    assert rendered.count('data-kaori-ansible-compact-plan') == 1


def test_review_plan_reuses_compact_operational_disclosure() -> None:
    root = Path(__file__).resolve().parents[3]
    source = (root / 'app/templates' / _PARTIAL.replace('_detail_validation.html', '_review_plan.html')).read_text(
        encoding='utf-8'
    )
    assert 'operational_section_card.shell_classes()' in source
    assert '<details class="group" data-kaori-ansible-plan-disclosure>' in source
    assert 'Show Details' in source
    assert 'Hide Details' in source
    assert source.index('id="ansible-review-plan-requirement"') < source.index('<details')
    assert source.count('id="ansible-review-plan-requirement"') == 1
    assert "plan_qualification.state == 'qualified_for_review'" in source
