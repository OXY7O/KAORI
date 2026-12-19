"""Native Runner inventory must come from the exact reviewed Plan and host cohort."""

from contextlib import contextmanager
from types import SimpleNamespace as Obj

import pytest

from app.infrastructure_automation.kubernetes import provision_admission_readback as service
from app.infrastructure_automation.kubernetes.inventory_document import network_intent_fingerprint

_POD = '10.233.64.0/18'
_SVC = '10.233.0.0/18'


def _records():
    assignments = []
    for i, role in ((14, 'control_plane'), (27, 'worker'), (53, 'worker')):
        uid = f'00000000-0000-4000-8000-{i:012d}'
        host = Obj(id=uid, name=f'node-{i}', address=f'192.168.174.{100 + i}')
        assignments.append(Obj(id=i, host_id=uid, host=host, role=role))
    summary = {'network_intent_fingerprint': network_intent_fingerprint(_POD, _SVC)}
    facts = {'pod_cidr': _POD, 'service_cidr': _SVC}
    return assignments, summary, facts


def test_plan_inventory_uses_governed_aliases_and_exact_cidrs():
    assignments, summary, facts = _records()
    inventory = service._project_locked_provision_inventory(assignments[::-1], summary, facts)
    assert inventory is not None
    assert [target.alias for target in inventory.targets] == ['kaori-14', 'kaori-27', 'kaori-53']
    assert [node.name for node in inventory.nodes] == ['node-14', 'node-27', 'node-53']
    assert (inventory.pod_cidr, inventory.service_cidr) == (_POD, _SVC)
    assert inventory.execution_authorized is False


@pytest.mark.parametrize('drift', ['network', 'missing_host', 'asset', 'duplicate_alias', 'wrong_role'])
def test_plan_inventory_denies_drift_without_fallback(drift):
    assignments, summary, facts = _records()
    if drift == 'network':
        facts['service_cidr'] = '10.234.0.0/18'
    if drift == 'missing_host':
        assignments[1].host = None
    if drift == 'asset':
        assignments[1].host.id = assignments[2].host.id
    if drift == 'duplicate_alias':
        assignments[1].id = assignments[2].id
    if drift == 'wrong_role':
        assignments[1].role = 'control_plane'
    assert service._project_locked_provision_inventory(assignments, summary, facts) is None


def test_worker_stages_locked_plan_values_without_accepting_a_caller_inventory(tmp_path, monkeypatch):
    assignments, summary, facts = _records()
    inventory = service._project_locked_provision_inventory(assignments, summary, facts)

    @contextmanager
    def begin():
        yield

    session = Obj(
        in_transaction=lambda: False,
        new=[],
        dirty=[],
        deleted=[],
        get_bind=lambda: Obj(dialect=Obj(name='postgresql')),
        begin=begin,
        execute=lambda _statement: Obj(scalar_one=lambda: 'read committed'),
    )
    monkeypatch.setattr(service, 'db', Obj(session=lambda: session))
    binding = object()
    evidence = Obj(binding=binding, execution_authorized=False)
    calls = []

    def read(bound, **kwargs):
        assert bound is binding
        calls.append('plan')
        return inventory

    @contextmanager
    def stage(**kwargs):
        assert kwargs == {
            'snapshot': tmp_path,
            'targets': inventory.targets,
            'nodes': inventory.nodes,
            'pod_cidr': _POD,
            'service_cidr': _SVC,
        }
        calls.append('stage')
        yield Obj(execution_authorized=False)

    monkeypatch.setattr(service, '_read_bound_plan_inventory', read)
    monkeypatch.setattr(service, 'stage_provision_runner_inputs', stage)
    prepared = service.PreparedProvisionWorker(tmp_path, evidence, lambda: False)

    with service.stage_current_provision_plan_inputs(prepared) as result:
        assert result.execution_authorized is False
    assert calls == ['plan', 'stage']

    cancelled = service.PreparedProvisionWorker(tmp_path, evidence, lambda: True)
    with pytest.raises(service.AutomationPilotDenied), service.stage_current_provision_plan_inputs(cancelled):
        pytest.fail('cancelled Run staged files')
    assert calls == ['plan', 'stage']
