"""Canonical Plan access correlation is tied to the exact locked resource set."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as Obj
from uuid import UUID

import pytest

from app.infrastructure_automation.kubernetes import provision_admission_readback as subject
from app.infrastructure_automation.kubernetes.provision_access_binding import ProvisionAccessBinding
from app.infrastructure_automation.kubernetes.provision_launch_binding import ProvisionLaunchBinding
from app.platform_operations.jobs.fingerprint import payload_fingerprint


@pytest.mark.parametrize('scenario', ('current', 'changed_ack', 'changed_plan', 'changed_resource', 'changed_members'))
def test_canonical_plan_access_requires_current_locked_resource_binding(monkeypatch, scenario):
    now = datetime(2026, 12, 15, tzinfo=UTC)
    expires = now + timedelta(minutes=5)
    keys = ('connection', 'host-1', 'host-2', 'host-3')
    ack = {'host_access_fingerprint': '1' * 64}
    exact = payload_fingerprint(
        {'active_resource_keys': list(keys), 'plan_acknowledgement_fingerprint': payload_fingerprint(ack)}
    )
    binding = ProvisionLaunchBinding(
        7, str(UUID(int=1)), str(UUID(int=2)), str(UUID(int=3)), 12,
        'a' * 64, exact, 'c' * 40, 'sha256:' + 'd' * 64, 'e' * 64, 'f' * 64,
    )
    current_ack = {'host_access_fingerprint': '2' * 64} if scenario == 'changed_ack' else ack
    current_plan = Obj(public_id=str(UUID(int=99)) if scenario == 'changed_plan' else binding.plan_public_id)
    current_keys = (*keys[:-1], 'host-4') if scenario == 'changed_resource' else keys
    members = [Obj(id=value) for value in (1, 2, 3)]
    connection = Obj(id=binding.connection_id)
    observations = []

    monkeypatch.setattr(subject, 'review_current_plan_acknowledgement', lambda **kwargs: current_ack, raising=False)
    monkeypatch.setattr(subject, '_plan_targets', lambda *_: (current_plan, current_keys), raising=False)
    monkeypatch.setattr(subject, '_read_locked_connection_and_assignments', lambda *_: (connection, members), raising=False)
    monkeypatch.setattr(
        subject, '_resource_keys', lambda *_: (*keys[:-1], 'host-4') if scenario == 'changed_members' else keys, raising=False
    )

    def resolve(**kwargs):
        assert kwargs['assignments'] == members and kwargs['connection'] is connection
        assert kwargs['expected_host_access_fingerprint'] == ack['host_access_fingerprint']
        observations.append(True)
        return ProvisionAccessBinding('3' * 64, expires)

    monkeypatch.setattr(subject, '_resolve_locked_plan_access_members', resolve, raising=False)
    result = subject._read_canonical_locked_plan_access(binding=binding, now=now, grant_expires_at=expires)
    assert len(observations) == int(scenario == 'current')
    if scenario == 'current':
        assert result is not None and not result.execution_authorized and not result.credentials_authorized
    else:
        assert result is None
