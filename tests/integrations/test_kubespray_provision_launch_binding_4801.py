"""Operation-specific launch evidence cannot be replaced by review evidence."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from app.infrastructure_automation.kubernetes.provision_launch_binding import (
    ProvisionLaunchBinding,
    ProvisionLaunchGrant,
    matches_provision_launch_grant,
)

NOW = datetime(2026, 12, 14, 4, tzinfo=UTC)


def _binding() -> ProvisionLaunchBinding:
    return ProvisionLaunchBinding(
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


def _grant(binding: ProvisionLaunchBinding) -> ProvisionLaunchGrant:
    return ProvisionLaunchGrant(
        binding=binding,
        approved_by=42,
        approved_at=NOW - timedelta(minutes=15),
        opens_at=NOW - timedelta(minutes=5),
        expires_at=NOW + timedelta(minutes=10),
    )


def test_matches_independent_current_provision_grant() -> None:
    binding = _binding()
    assert matches_provision_launch_grant(_grant(binding), current=binding, now=NOW)


@pytest.mark.parametrize(
    ('field', 'value'),
    [
        ('connection_id', 23),
        ('run_public_id', str(UUID(int=4))),
        ('plan_public_id', str(UUID(int=4))),
        ('reservation_id', str(UUID(int=4))),
        ('requested_by', 43),
        ('plan_fingerprint', '1' * 64),
        ('targets_fingerprint', '2' * 64),
        ('source_sha', '3' * 40),
        ('environment_digest', 'sha256:' + '4' * 64),
        ('worker_fingerprint', '5' * 64),
        ('apply_source_fingerprint', '6' * 64),
    ],
)
def test_single_drift_invalidates_sealed_binding(field: str, value: str | int) -> None:
    binding = _binding()
    assert not matches_provision_launch_grant(_grant(binding), current=replace(binding, **{field: value}), now=NOW)


def test_review_only_reservation_never_matches() -> None:
    binding = _binding()
    review = {
        'reservation_id': binding.reservation_id,
        'plan_job_public_id': binding.plan_public_id,
        'plan_fingerprint': binding.plan_fingerprint,
    }
    assert not matches_provision_launch_grant(review, current=binding, now=NOW)


@pytest.mark.parametrize(
    ('field', 'value'),
    [
        ('connection_id', True),
        ('run_public_id', str(UUID(int=2))),
        ('plan_public_id', str(UUID(int=0))),
        ('reservation_id', 'missing'),
        ('requested_by', 0),
        ('plan_fingerprint', 'A' * 64),
        ('targets_fingerprint', ''),
        ('source_sha', 'main'),
        ('environment_digest', 'mutable:tag'),
        ('worker_fingerprint', 'none'),
    ],
)
def test_equal_but_malformed_bindings_fail_closed(field: str, value: str | int) -> None:
    binding = replace(_binding(), **{field: value})
    assert not matches_provision_launch_grant(_grant(binding), current=binding, now=NOW)


@pytest.mark.parametrize(
    ('field', 'value'),
    [
        ('approved_by', 41),
        ('approved_by', True),
        ('approved_at', NOW + timedelta(seconds=1)),
        ('approved_at', NOW.replace(tzinfo=None)),
        ('opens_at', NOW + timedelta(seconds=1)),
        ('expires_at', NOW),
        ('expires_at', NOW.replace(tzinfo=None)),
    ],
)
def test_disallowed_approver_or_time_fails_closed(field: str, value: object) -> None:
    binding = _binding()
    grant = replace(_grant(binding), **{field: value})
    assert not matches_provision_launch_grant(grant, current=binding, now=NOW)
