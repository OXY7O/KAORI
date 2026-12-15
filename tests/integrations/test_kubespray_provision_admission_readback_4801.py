"""Compose claim, runtime and access evidence without opening a transport."""

from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from uuid import UUID

import pytest

from app.infrastructure_automation.kubernetes.provision_access_binding import ProvisionAccessBinding
from app.infrastructure_automation.kubernetes.provision_launch_authority import VerifiedProvisionGrant
from app.infrastructure_automation.kubernetes.provision_launch_binding import (
    ProvisionLaunchBinding,
    ProvisionLaunchGrant,
)
from app.infrastructure_automation.kubernetes.provision_launch_claim import StagedProvisionLaunchClaim
from app.infrastructure_automation.kubernetes.provision_launch_coordinator import CommittedProvisionEvidence
from app.infrastructure_automation.kubernetes.provision_runtime_authority import ProvisionRuntimeMeasurement
from app.infrastructure_automation.kubernetes.provision_worker_prepare import PreparedProvisionWorker

NOW = datetime(2026, 12, 15, 4, tzinfo=UTC)


@pytest.mark.parametrize('scenario', ('stable', 'claim_cancelled', 'runtime_changed', 'access_changed'))
def test_rechecks_both_evidence_sources_and_current_claim(monkeypatch, scenario):
    module = import_module('app.infrastructure_automation.kubernetes.provision_admission_readback')
    binding = ProvisionLaunchBinding(
        21,
        str(UUID(int=1)),
        str(UUID(int=2)),
        str(UUID(int=3)),
        41,
        'a' * 64,
        'b' * 64,
        'c' * 40,
        'sha256:' + 'd' * 64,
        'e' * 64,
        'f' * 64,
    )
    end = NOW + timedelta(minutes=4)
    grant = VerifiedProvisionGrant(ProvisionLaunchGrant(binding, 42, NOW, NOW, end), '1' * 64)
    claim = StagedProvisionLaunchClaim(binding.run_public_id, '2' * 64)
    cancel_sequence = iter((False, False, scenario == 'claim_cancelled'))
    prepared = PreparedProvisionWorker(
        Path('/disposable-fixture'), CommittedProvisionEvidence(claim, binding, grant), lambda: next(cancel_sequence)
    )
    short = NOW + timedelta(minutes=1)
    runtime = ProvisionRuntimeMeasurement('3' * 64, NOW, end)
    access = ProvisionAccessBinding('4' * 64, short)
    runtime_second = ProvisionRuntimeMeasurement('5' * 64, NOW, end) if scenario == 'runtime_changed' else runtime
    access_second = ProvisionAccessBinding('6' * 64, short) if scenario == 'access_changed' else access
    runtime_reads = iter((runtime, runtime_second))
    access_reads = iter((access, access_second))

    def read_runtime(*, claim, grant, now):
        assert claim is prepared.evidence.claim and grant is prepared.evidence.grant and now == NOW
        return next(runtime_reads)

    monkeypatch.setattr(module, 'read_provision_runtime_measurement', read_runtime)
    monkeypatch.setattr(module, '_utc_now', lambda: NOW)
    monkeypatch.setattr(module, '_read_access_in_transaction', lambda reader, current, now: reader(current, now))
    observed = module.read_current_provision_admission(
        prepared, read_access=lambda current, now: next(access_reads) if current == binding and now == NOW else None
    )
    if scenario != 'stable':
        assert observed is None
    else:
        assert observed is not None and observed.expires_at == short
        assert not observed.credentials_authorized and not observed.execution_authorized
