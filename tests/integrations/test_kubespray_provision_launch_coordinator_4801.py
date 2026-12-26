"""Canonical provision coordinator denies drift before handing off to the claim."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.infrastructure_automation.kubernetes import provision_launch_coordinator as service
from app.infrastructure_automation.kubernetes import provision_source as source_service
from app.platform_operations.jobs.fingerprint import payload_fingerprint


@pytest.fixture
def scope(monkeypatch):
    run, plan_id, reservation = (str(uuid4()) for _ in range(3))
    keys = tuple(str(n) for n in range(7))
    plan = SimpleNamespace(id=6, public_id=plan_id)
    adoption = SimpleNamespace(adopted_by_user_id=3)
    approval = {'source_sha': 'b' * 40, 'execution_environment_digest': 'sha256:' + 'c' * 64, 'approved_by': 4}
    state = {
        'run': (8, 21, {'plan_fingerprint': 'a' * 64, 'reservation_id': reservation}),
        'adoption': adoption,
        'keys': keys,
        'approval': approval,
        'history': 'a' * 64,
    }
    order = []
    passed = []

    def execute(statement):
        if statement.column_descriptions[0]['name'] == 'id':
            order.append('run-selector')
            return SimpleNamespace(one_or_none=lambda: state['run'])
        order.append('adoption-lock')
        return SimpleNamespace(scalar_one_or_none=lambda: state['adoption'])

    session = SimpleNamespace(
        execute=execute,
        in_transaction=lambda: True,
        new=[],
        dirty=[],
        deleted=[],
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name='postgresql')),
    )

    def review(**_):
        order.append('current-plan-review')
        return state['approval']

    def targets(*_, **__):
        order.append('plan-target-lock')
        return plan, keys

    def rows(_):
        order.append('reservation-lock')
        return [SimpleNamespace(resource_key=key) for key in state['keys']]

    def claim(**kwargs):
        order.append('claim')
        passed.append(kwargs)
        return 'staged'

    monkeypatch.setattr(service, 'db', SimpleNamespace(session=lambda: session))
    monkeypatch.setattr(service, 'review_current_plan_acknowledgement', review)
    monkeypatch.setattr(service, '_plan_targets', targets)
    monkeypatch.setattr(service, '_historical_fingerprint', lambda *_: state['history'])
    monkeypatch.setattr(service, '_reservation_rows', rows)
    monkeypatch.setattr(service, '_require_claims', lambda *_: None)
    monkeypatch.setattr(service, '_stage_provision_launch_claim', claim)
    return SimpleNamespace(
        run=run,
        plan=plan_id,
        reservation=reservation,
        keys=keys,
        approval=approval,
        state=state,
        provision=source_service.ProvisionSourceCandidate(
            source_service._OPERATIONS_REVISION,
            source_service._PROFILE_SHA256,
            source_service._UPSTREAM_COMMIT,
            source_service._UPSTREAM_TREE,
        ),
        order=order,
        passed=passed,
    )


def _stage(scope):
    return service._stage_current_provision_launch(
        run_public_id=scope.run,
        task_id='trusted-delivery',
        worker_fingerprint='d' * 64,
        provision_source=scope.provision,
    )


def test_builds_binding_from_current_plan_and_reserved_targets(scope):
    assert _stage(scope) == 'staged'
    assert scope.order == [
        'run-selector',
        'current-plan-review',
        'plan-target-lock',
        'adoption-lock',
        'reservation-lock',
        'current-plan-review',
        'claim',
    ]
    (handoff,) = scope.passed
    assert handoff['expected_approver'] == 4
    expected_apply_bundle = source_service.provision_source_fingerprint(scope.provision)
    assert expected_apply_bundle is not None
    assert handoff['current'].apply_source_fingerprint == expected_apply_bundle
    binding = handoff['current']
    assert (binding.connection_id, binding.run_public_id, binding.plan_public_id) == (21, scope.run, scope.plan)
    assert (binding.reservation_id, binding.requested_by, binding.plan_fingerprint) == (scope.reservation, 3, 'a' * 64)
    assert binding.targets_fingerprint == payload_fingerprint(
        {
            'active_resource_keys': list(scope.keys),
            'plan_acknowledgement_fingerprint': payload_fingerprint(scope.approval),
        }
    )
    assert (binding.source_sha, binding.environment_digest, binding.worker_fingerprint) == (
        'b' * 40,
        'sha256:' + 'c' * 64,
        'd' * 64,
    )


@pytest.mark.parametrize(
    ('field', 'value'), [('run', None), ('approval', None), ('adoption', None), ('history', 'e' * 64), ('keys', ())]
)
def test_drift_never_stages_claim(scope, field, value):
    scope.state[field] = value
    assert _stage(scope) is None
    assert not scope.passed


def test_acknowledgement_revoked_while_locks_are_held(scope, monkeypatch):
    reviews = iter((scope.approval, None))
    monkeypatch.setattr(service, 'review_current_plan_acknowledgement', lambda **_: next(reviews))
    assert _stage(scope) is None
    assert not scope.passed


def test_unqualified_apply_source_stops_before_reading_the_run(scope):
    scope.provision = replace(scope.provision, operations_revision='0' * 40)
    assert _stage(scope) is None
    assert scope.order == []


@pytest.mark.parametrize('case', ('success', 'wrong_delivery', 'already_started', 'cancelled', 'expired'))
def test_queued_apply_start_is_one_attempt_for_the_exact_delivery(monkeypatch, case):
    now = datetime.now(UTC)
    binding = SimpleNamespace(run_public_id=str(uuid4()))
    grant = SimpleNamespace(grant=SimpleNamespace(binding=binding, expires_at=now + timedelta(minutes=2)))
    job = SimpleNamespace(
        operation=service.KUBESPRAY_APPLY_OPERATION,
        celery_task_id='wrong' if case == 'wrong_delivery' else 'delivery',
        status='running' if case == 'already_started' else 'queued',
        attempt_count=1 if case == 'already_started' else 0,
        max_attempts=1,
        started_at=None,
        completed_at=None,
        cancel_requested_at=now if case == 'cancelled' else None,
        expires_at=now - timedelta(seconds=1) if case == 'expired' else None,
    )
    flushes = []
    session = SimpleNamespace(scalar=lambda _: job, flush=lambda: flushes.append(True))
    monkeypatch.setattr(service, 'db', SimpleNamespace(session=lambda: session))
    result = service._stage_queued_provision_start(current=binding, task_id='delivery', grant=grant)
    assert result is (case == 'success')
    if case == 'success':
        assert job.status == 'running'
        assert job.attempt_count == 1
        assert job.started_at is not None
        assert job.expires_at == grant.grant.expires_at
        assert not service._stage_queued_provision_start(current=binding, task_id='delivery', grant=grant)
    assert len(flushes) == int(case == 'success')
