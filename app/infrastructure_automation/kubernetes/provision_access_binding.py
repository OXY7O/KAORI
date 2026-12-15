"""Bind existing offline host-access evidence to the exact Kubespray Apply cohort.

The caller must derive targets and evidence from canonical locked Plan records
and requalify the current claim and grant. This is only metadata correlation:
no provider connection, secret reads, SSH or launch permission.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.kubernetes.provision_launch_binding import ProvisionLaunchBinding, _well_formed
from app.infrastructure_automation.remote_access_evidence import RemoteAccessEvidence
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.source import AutomationPilotDenied

_DIGEST = re.compile(r'[a-f0-9]{64}')


@dataclass(frozen=True, slots=True, repr=False)
class ProvisionHostAccessMember:
    target: RemoteFactsTarget
    reference_fingerprint: str
    access: RemoteAccessEvidence


@dataclass(frozen=True, slots=True, repr=False)
class ProvisionAccessBinding:
    fingerprint: str
    expires_at: datetime
    host_count: Literal[3] = field(default=3, init=False)
    credentials_authorized: Literal[False] = field(default=False, init=False)
    execution_authorized: Literal[False] = field(default=False, init=False)


def _digest(value: object) -> bool:
    return type(value) is str and _DIGEST.fullmatch(value) is not None


def qualify_provision_access_binding(
    *,
    binding: ProvisionLaunchBinding,
    targets: tuple[RemoteFactsTarget, ...],
    members: tuple[ProvisionHostAccessMember, ...],
    now: datetime,
    grant_expires_at: datetime,
) -> ProvisionAccessBinding | None:
    """Accept only the complete current match; return no individual host or provider details."""
    if (
        not _well_formed(binding)
        or type(now) is not datetime
        or now.tzinfo is not UTC
        or type(grant_expires_at) is not datetime
        or grant_expires_at.tzinfo is not UTC
        or now >= grant_expires_at
        or type(members) is not tuple
        or len(members) != 3
        or any(type(member) is not ProvisionHostAccessMember for member in members)
    ):
        return None
    try:
        expected = _qualified_targets(targets)
        observed = _qualified_targets(tuple(member.target for member in members))
    except AutomationPilotDenied:
        return None
    if observed != expected:
        return None
    rows: list[dict[str, object]] = []
    expiry = grant_expires_at
    for member in sorted(members, key=lambda item: item.target.alias):
        access = member.access
        if (
            type(access) is not RemoteAccessEvidence
            or access.execution_authorized is not False
            or not _digest(access.fingerprint)
            or not _digest(member.reference_fingerprint)
            or type(access.expires_at) is not datetime
            or access.expires_at.tzinfo is not UTC
            or access.expires_at <= now
        ):
            return None
        rows.append(
            {
                'target': asdict(member.target),
                'credential_reference': member.reference_fingerprint,
                'access_proof': access.fingerprint,
                'access_expires_at': access.expires_at.isoformat(),
            }
        )
        expiry = min(expiry, access.expires_at)
    statement = {
        'schema': 'kaori.kubespray.provision_access_binding.v1',
        'binding': asdict(binding),
        'expires_at': expiry.isoformat(),
        'members': rows,
    }
    return ProvisionAccessBinding(sha256(canonical_statement(statement)).hexdigest(), expiry)
