"""Apply credential and trust metadata must cover exactly the planned host set."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from uuid import UUID

import pytest

from app.infrastructure_automation.kubernetes.provision_launch_binding import ProvisionLaunchBinding
from app.infrastructure_automation.remote_access_evidence import RemoteAccessEvidence
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget

NOW = datetime(2026, 12, 15, 3, tzinfo=UTC)
_MODULE = 'app.infrastructure_automation.kubernetes.provision_access_binding'


@pytest.fixture
def current():
    binding = ProvisionLaunchBinding(
        connection_id=21,
        run_public_id=str(UUID(int=1)),
        plan_public_id=str(UUID(int=2)),
        reservation_id=str(UUID(int=3)),
        requested_by=41,
        plan_fingerprint='a' * 64,
        targets_fingerprint='b' * 64,
        source_sha='c' * 40,
        environment_digest='sha256:' + 'd' * 64,
        worker_fingerprint='e' * 64,
        apply_source_fingerprint='f' * 64,
    )
    targets = tuple(
        RemoteFactsTarget(f'kaori-{i}', str(UUID(int=i + 10)), role)
        for i, role in enumerate(('control_plane', 'worker', 'worker'), start=1)
    )
    return binding, targets


def _inputs(current):
    service = import_module(_MODULE)
    binding, targets = current
    members = tuple(
        service.ProvisionHostAccessMember(
            target=target,
            reference_fingerprint=str(index) * 64,
            access=RemoteAccessEvidence(str(index + 3) * 64, NOW + timedelta(minutes=index)),
        )
        for index, target in enumerate(targets, start=1)
    )
    return service, binding, targets, members


def _qualify(service, binding, targets, members):
    return service.qualify_provision_access_binding(
        binding=binding, targets=targets, members=members, now=NOW, grant_expires_at=NOW + timedelta(minutes=4)
    )


def test_exact_cohort_is_canonical_and_does_not_authorize_ssh(current):
    service, binding, targets, members = _inputs(current)
    result = _qualify(service, binding, targets, members)
    assert result is not None
    assert result == _qualify(service, binding, targets[::-1], members[::-1])
    assert result.expires_at == NOW + timedelta(minutes=1)
    assert result.host_count == 3
    assert not result.credentials_authorized and not result.execution_authorized
    assert not hasattr(result, 'members')


@pytest.mark.parametrize(
    'mismatch', ['fewer', 'duplicate_alias', 'host_replacement', 'role_drift', 'expired', 'untrusted']
)
def test_wrong_or_stale_host_access_is_denied(current, mismatch):
    service, binding, targets, members = _inputs(current)
    first, second, third = members
    if mismatch == 'fewer':
        revised = (first, second)
    elif mismatch == 'duplicate_alias':
        revised = (first, second, second)
    elif mismatch == 'host_replacement':
        revised = (first, second, replace(third, target=replace(third.target, asset_id=str(UUID(int=99)))))
    elif mismatch == 'role_drift':
        revised = (replace(first, target=replace(first.target, role='worker')), second, third)
    elif mismatch == 'expired':
        revised = (first, second, replace(third, access=replace(third.access, expires_at=NOW)))
    else:
        revised = (first, second, replace(third, access=replace(third.access, execution_authorized=True)))
    assert _qualify(service, binding, targets, revised) is None


def test_credential_or_host_trust_rotation_changes_the_digest(current):
    service, binding, targets, members = _inputs(current)
    first, second, third = members
    original = _qualify(service, binding, targets, members)
    assert original is not None
    for changed in (
        replace(first, reference_fingerprint='7' * 64),
        replace(first, access=replace(first.access, fingerprint='8' * 64)),
    ):
        observed = _qualify(service, binding, targets, (changed, second, third))
        assert observed is not None and observed.fingerprint != original.fingerprint
