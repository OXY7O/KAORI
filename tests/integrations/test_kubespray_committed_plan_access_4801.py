"""Current scope and independently verified grant gate offline Plan readback."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from app.infrastructure_automation.kubernetes import provision_admission_readback as subject
from app.infrastructure_automation.kubernetes.provision_access_binding import ProvisionAccessBinding
from app.infrastructure_automation.kubernetes.provision_launch_authority import VerifiedProvisionGrant
from app.infrastructure_automation.kubernetes.provision_launch_binding import ProvisionLaunchBinding, ProvisionLaunchGrant

NOW = datetime(2026, 12, 15, tzinfo=UTC)


@pytest.mark.parametrize('scenario', ('current', 'binding_drift', 'checker_drift', 'grant_before', 'grant_after'))
def test_access_observation_requalifies_scope_and_independent_grant_before_and_after(monkeypatch, scenario):
    identity = ProvisionLaunchBinding(
        7, str(UUID(int=1)), str(UUID(int=2)), str(UUID(int=3)), 12,
        'a' * 64, 'b' * 64, 'c' * 40, 'sha256:' + 'd' * 64, 'e' * 64, 'f' * 64,
    )
    expected = VerifiedProvisionGrant(
        ProvisionLaunchGrant(identity, 13, NOW, NOW, NOW + timedelta(minutes=5)), '1' * 64
    )
    drifted = replace(expected, fingerprint='2' * 64)
    first = drifted if scenario == 'grant_before' else expected
    second = drifted if scenario == 'grant_after' else expected
    replies = iter((first, second))
    current = replace(identity, targets_fingerprint='3' * 64) if scenario == 'binding_drift' else identity
    checker = 14 if scenario == 'checker_drift' else 13
    locked_calls = []

    monkeypatch.setattr(subject, '_current_provision_launch_binding', lambda **kwargs: (current, checker), raising=False)
    monkeypatch.setattr(subject, 'read_verified_provision_grant', lambda **kwargs: next(replies), raising=False)
    monkeypatch.setattr(subject, '_utc_now', lambda: NOW)

    def observe_locked(*, binding, now, grant_expires_at):
        assert binding == identity and now == NOW and grant_expires_at == expected.grant.expires_at
        locked_calls.append(True)
        return ProvisionAccessBinding('4' * 64, expected.grant.expires_at)

    result = subject._read_current_plan_access_from_locked_transaction(
        expected_grant=expected, task_id='fixture-task', provision_source=None, now=NOW, read_locked=observe_locked,
    )
    if scenario == 'current':
        assert result is not None and result.execution_authorized is False and result.credentials_authorized is False
    else:
        assert result is None
    assert len(locked_calls) == int(scenario in ('current', 'grant_after'))
