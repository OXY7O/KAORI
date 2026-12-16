"""Join Plan-matched host references and offline access without transport."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as Obj
from uuid import UUID

import pytest

from app.infrastructure_automation.kubernetes import provision_access_binding as service
from app.infrastructure_automation.kubernetes.provision_launch_binding import ProvisionLaunchBinding
from app.infrastructure_automation.remote_access_evidence import RemoteAccessEvidence


@pytest.mark.parametrize('case', ('exact', 'wrong_scope', 'wrong_role', 'stale_plan', 'missing_proof'))
def test_resolve_host_access_reads_only_exact_plan_bound_members(monkeypatch, case):
    now = datetime(2026, 12, 15, tzinfo=UTC)
    grant_expiry = now + timedelta(minutes=4)
    proof_expiry = now + timedelta(minutes=1)
    identity = ProvisionLaunchBinding(
        7, str(UUID(int=1)), str(UUID(int=2)), str(UUID(int=3)), 12,
        'a' * 64, 'b' * 64, 'c' * 40, 'sha256:' + 'd' * 64, 'e' * 64, 'f' * 64,
    )
    connection = Obj(id=8 if case == 'wrong_scope' else 7)
    members = [
        Obj(id=index, host_id=str(UUID(int=index + 10)), role=role, integration_instance_id=7, enabled=True)
        for index, role in enumerate(('control_plane', 'worker', 'worker'), start=1)
    ]
    if case == 'wrong_role':
        members[-1].role = 'control_plane'
    read_calls = []
    target_calls = []

    def read_refs(current, assignments, *, expected_fingerprint, now):
        assert current is connection and assignments == members and expected_fingerprint == '1' * 64
        target_calls.append(True)
        return None if case == 'stale_plan' else tuple((index, str(index) * 64) for index in range(1, 4))

    def read_proof(*, actor_user_id, connection_id, assignment_id, expected_reference_fingerprint, now):
        assert actor_user_id == 12 and connection_id == 7
        assert expected_reference_fingerprint == str(assignment_id) * 64
        read_calls.append(assignment_id)
        if case == 'missing_proof' and assignment_id == 2:
            return None
        return RemoteAccessEvidence('2' * 64, proof_expiry)

    monkeypatch.setattr(service, '_match_committed_pilot_access_references', read_refs, raising=False)
    monkeypatch.setattr(service, '_review_plan_bound_host_access', read_proof, raising=False)
    result = service._resolve_locked_plan_access_members(
        binding=identity, connection=connection, assignments=members,
        expected_host_access_fingerprint='1' * 64, now=now, grant_expires_at=grant_expiry,
    )
    if case == 'exact':
        assert result is not None and result.expires_at == proof_expiry
        assert result.credentials_authorized is False and result.execution_authorized is False
        assert read_calls == [1, 2, 3]
    else:
        assert result is None
        assert read_calls == ([1, 2] if case == 'missing_proof' else [])
    assert len(target_calls) == int(case not in ('wrong_scope', 'wrong_role'))
