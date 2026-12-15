"""The private admission entrypoint uses only the canonical DB access reader."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from app.infrastructure_automation.kubernetes import provision_admission_readback as subject
from app.infrastructure_automation.kubernetes.provision_access_binding import ProvisionAccessBinding
from app.infrastructure_automation.kubernetes.provision_launch_authority import VerifiedProvisionGrant
from app.infrastructure_automation.kubernetes.provision_launch_binding import ProvisionLaunchBinding, ProvisionLaunchGrant
from app.infrastructure_automation.kubernetes.provision_launch_claim import StagedProvisionLaunchClaim
from app.infrastructure_automation.kubernetes.provision_launch_coordinator import CommittedProvisionEvidence
from app.infrastructure_automation.kubernetes.provision_worker_prepare import PreparedProvisionWorker


@pytest.mark.parametrize(
    'scenario',
    (
        'exact', 'wrong_engine_binding', 'disallowed_prepared', 'execution_prepared',
        'execution_evidence', 'mismatched_grant', 'empty_task', 'oversized_task', 'nonstring_task',
    ),
)
def test_canonical_admission_entrypoint_selects_only_the_canonical_reader(monkeypatch, scenario):
    now = datetime(2026, 12, 15, tzinfo=UTC)
    expiry = now + timedelta(minutes=5)
    binding = ProvisionLaunchBinding(
        7, str(UUID(int=1)), str(UUID(int=2)), str(UUID(int=3)), 12,
        'a' * 64, 'b' * 64, 'c' * 40, 'sha256:' + 'd' * 64, 'e' * 64, 'f' * 64,
    )
    grant = VerifiedProvisionGrant(ProvisionLaunchGrant(binding, 13, now, now, expiry), '1' * 64)
    claim = StagedProvisionLaunchClaim(binding.run_public_id, '2' * 64)
    prepared = PreparedProvisionWorker(Path('/fixture'), CommittedProvisionEvidence(claim, binding, grant), lambda: False)
    if scenario == 'disallowed_prepared':
        prepared = replace(prepared, credentials_authorized=True)
    elif scenario == 'execution_prepared':
        prepared = replace(prepared, execution_authorized=True)
    elif scenario == 'execution_evidence':
        prepared = replace(prepared, evidence=replace(prepared.evidence, execution_authorized=True))
    elif scenario == 'mismatched_grant':
        other = replace(grant, grant=replace(grant.grant, binding=replace(binding, connection_id=8)))
        prepared = replace(prepared, evidence=replace(prepared.evidence, grant=other))
    task_id = {'empty_task': '', 'oversized_task': 'x' * 65, 'nonstring_task': 42}.get(scenario, 'fixture-task')
    observed = ProvisionAccessBinding('3' * 64, expiry)
    result = subject.ProvisionAdmissionReadback('4' * 64, expiry)
    source = object()
    calls = []

    def scope(*, expected_grant, task_id, provision_source, now, read_locked):
        assert expected_grant is grant and task_id == 'fixture-task' and provision_source is source
        assert read_locked is subject._read_canonical_locked_plan_access
        calls.append(True)
        return observed

    def engine(current, *, read_access):
        assert scenario in ('exact', 'wrong_engine_binding'), 'rejected input reached engine'
        assert current is prepared
        requested = replace(binding, connection_id=8) if scenario == 'wrong_engine_binding' else binding
        return result if read_access(requested, now) is observed else None

    monkeypatch.setattr(subject, '_read_current_plan_access_from_locked_transaction', scope)
    monkeypatch.setattr(subject, 'read_current_provision_admission', engine)
    actual = subject._read_canonical_provision_admission(
        prepared, task_id=task_id, provision_source=source
    )
    assert actual is (result if scenario == 'exact' else None)
    assert len(calls) == int(scenario == 'exact')
