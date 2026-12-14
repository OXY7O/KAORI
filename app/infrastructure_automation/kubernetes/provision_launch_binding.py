"""Compare trusted Kubespray launch evidence; never authenticate or consume a grant.

Only the transactional worker boundary may load authoritative evidence and
claim execution. This helper reads no credentials and launches nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class ProvisionLaunchBinding:
    connection_id: int
    run_public_id: str
    plan_public_id: str
    reservation_id: str
    requested_by: int
    plan_fingerprint: str
    targets_fingerprint: str
    source_sha: str
    environment_digest: str
    worker_fingerprint: str
    apply_source_fingerprint: str


@dataclass(frozen=True, slots=True)
class ProvisionLaunchGrant:
    binding: ProvisionLaunchBinding
    approved_by: int
    approved_at: datetime
    opens_at: datetime
    expires_at: datetime


def _well_formed(binding: object) -> bool:
    if type(binding) is not ProvisionLaunchBinding:
        return False
    ids = (binding.run_public_id, binding.plan_public_id, binding.reservation_id)
    return (
        type(binding.connection_id) is int
        and binding.connection_id > 0
        and type(binding.requested_by) is int
        and binding.requested_by > 0
        and all(
            type(value) is str
            and re.fullmatch(r'[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}', value)
            and value != '00000000-0000-0000-0000-000000000000'
            for value in ids
        )
        and len(set(ids)) == 3
        and all(
            type(value) is str and re.fullmatch(pattern, value)
            for value, pattern in (
                (binding.plan_fingerprint, r'[a-f0-9]{64}'),
                (binding.targets_fingerprint, r'[a-f0-9]{64}'),
                (binding.source_sha, r'[a-f0-9]{40}'),
                (binding.environment_digest, r'sha256:[a-f0-9]{64}'),
                (binding.worker_fingerprint, r'[a-f0-9]{64}'),
                (binding.apply_source_fingerprint, r'[a-f0-9]{64}'),
            )
        )
    )


def matches_provision_launch_grant(grant: object, *, current: ProvisionLaunchBinding, now: datetime) -> bool:
    """Check exact bindings and freshness without granting side-effect authority."""
    if (
        type(grant) is not ProvisionLaunchGrant
        or not _well_formed(current)
        or not _well_formed(grant.binding)
        or grant.binding != current
        or type(grant.approved_by) is not int
        or grant.approved_by <= 0
        or grant.approved_by == current.requested_by
        or not all(
            type(value) is datetime and value.utcoffset() is not None
            for value in (grant.approved_at, grant.opens_at, grant.expires_at, now)
        )
    ):
        return False
    return grant.approved_at <= now and grant.opens_at <= now < grant.expires_at
