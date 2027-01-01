"""Full artifact admission is separate from partial run and package setup."""

from datetime import timedelta
from hashlib import sha256

import pytest
from test_native_dns_base_context_4800 import packet

from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_full_base_context import build_full_base
from scripts.devcontainer.result_live_launcher import LiveResultDeployment


def fixture():
    from scripts.devcontainer import native_full_artifact_admission as admission

    base, deployment, now = packet()
    scope = base['scope']
    plan = CombinedDeploymentPlan(
        LiveResultDeployment(
            scope['project'],
            scope['connection_id'],
            scope['source'],
            'sha256:' + 'a' * 64,
            'b' * 64,
            'sha256:' + 'c' * 64,
        )
    )
    status = dict(
        schema='kaori.automation.combined_native_setup_status.v1',
        scope=scope,
        intent_fingerprint='1' * 64,
        package_fingerprint='2' * 64,
        installation_fingerprint='3' * 64,
        registry_fingerprint='4' * 64,
        policy_generation='5' * 64,
        registered=sorted(admission.PURPOSES),
        unavailable=[],
        issued_at=now.isoformat(),
        expires_at=base['expires_at'],
        **{f: False for f in admission.FLAGS},
    )
    full = build_full_base(base, inventory_source_revision='9' * 40)
    return plan, canonical(status), full, now


def test_offer_cannot_inherit_partial_or_setup_authority():
    from scripts.devcontainer import native_full_artifact_admission as admission

    plan, status, full, now = fixture()
    raw = admission.build_offer(
        plan=plan, setup_wire=status, base=full, issued_at=now, expires_at=now + timedelta(seconds=60), now=now
    )
    data = admission.parse_offer(raw, now=now)
    assert data['purpose'] == 'prepare-full-native-artifacts-only'
    assert data['plan_fingerprint'] == plan.fingerprint
    assert data['setup_fingerprint'] == sha256(status).hexdigest()
    assert all(data[k] is False for k in admission.FLAGS)
    for k, val in [
        ('purpose', 'combined-partial'),
        ('plan_fingerprint', 'f' * 64),
        ('execution_authorized', True),
        ('policy_generation', '../foreign'),
    ]:
        with pytest.raises(ValueError):
            admission.parse_offer(canonical(dict(data, **{k: val})), now=now)


@pytest.mark.parametrize('fault', [None, 'plan', 'status', 'base', 'approval', 'late'])
def test_admitted_plan_reader_requires_current_independent_dual_approval(fault):
    from scripts.devcontainer import native_full_artifact_admission as admission

    plan, status, full, now = fixture()
    raw = admission.build_offer(
        plan=plan, setup_wire=status, base=full, issued_at=now, expires_at=now + timedelta(seconds=60), now=now
    )
    data = admission.parse_offer(raw, now=now)
    approval = admission.approval_statement(
        data, offer_fingerprint=sha256(raw).hexdigest(), owner_decision='7' * 64, checker_decision='8' * 64
    )
    actual = {'plan': plan, 'status': status, 'base': full, 'approval': approval, 'now': now, 'offer': raw}
    read = admission.bind_admitted_full_plan(
        raw,
        read_offer=lambda: actual['offer'],
        read_artifacts=lambda: actual['plan'],
        read_setup=lambda: actual['status'],
        read_base=lambda: actual['base'],
        read_approval=lambda ref: actual['approval'],
        clock=lambda: actual['now'],
    )
    assert read() == plan.encode()
    if fault == 'plan':
        actual['plan'] = None
    elif fault == 'status':
        actual['status'] = None
    elif fault == 'base':
        actual['base'] = dict(full, inventory_source_revision='8' * 40)
    elif fault == 'approval':
        actual['approval'] = dict(approval, checker_decision=approval['owner_decision'])
    elif fault == 'late':
        actual['now'] = now + timedelta(seconds=60)
    if fault:
        with pytest.raises(ValueError):
            read()
    else:
        assert read() == plan.encode()


def test_final_approval_cannot_hide_artifact_drift():
    from scripts.devcontainer import native_full_artifact_admission as admission

    plan, status, full, now = fixture()
    raw = admission.build_offer(
        plan=plan, setup_wire=status, base=full, issued_at=now, expires_at=now + timedelta(seconds=60), now=now
    )
    approval = admission.approval_statement(
        admission.parse_offer(raw, now=now),
        offer_fingerprint=sha256(raw).hexdigest(),
        owner_decision='7' * 64,
        checker_decision='8' * 64,
    )
    state = {'plan': plan, 'count': 0, 'drift': False}

    def read_approval(_):
        state['count'] += 1
        if state['drift'] and state['count'] % 2 == 0:
            state['plan'] = None
        return approval

    read = admission.bind_admitted_full_plan(
        raw,
        read_offer=lambda: raw,
        read_artifacts=lambda: state['plan'],
        read_setup=lambda: status,
        read_base=lambda: full,
        read_approval=read_approval,
        clock=lambda: now,
    )
    state['drift'] = True
    with pytest.raises(ValueError):
        read()
