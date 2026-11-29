"""Offline signed partial facts handoff candidate (#5555).

No runtime key selection, execution, database commit or replay consumption.
The caller must independently authenticate the runtime evidence and key,
derive the exact current job/attempt binding and lock one-time consumption.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.infrastructure_automation.kubernetes.kubespray_preflight import SUPPORTED_OPERATING_SYSTEMS
from app.infrastructure_automation.remote_preflight_facts import (
    RemoteFactsReview,
    RemoteFactsTarget,
    RemoteLinuxFacts,
    _integer,
    _qualified_targets,
    _text,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from app.integrations.secrets_management.secrets_pki.providers.credential_version_proof import (
    canonical_statement,
    verify_statement,
)

_SCHEMA = 'kaori.automation.remote_facts_handoff.v1'
_HEX = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')
_MAX_BYTES = 16384
_MAX_VALIDITY = timedelta(minutes=5)


@dataclass(frozen=True, slots=True, repr=False)
class RemoteResultBinding:
    job_public_id: str
    attempt_nonce: str
    parameter_fingerprint: str
    source_review_fingerprint: str
    worker_review_fingerprint: str
    target_review_fingerprint: str
    runtime_evidence_fingerprint: str


@dataclass(frozen=True, slots=True, repr=False)
class RemoteResultReview:
    fingerprint: str
    facts: RemoteFactsReview
    expires_at: datetime
    execution_authorized: bool = False


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Remote facts handoff is unavailable or unqualified')


def _binding(binding: RemoteResultBinding) -> dict[str, str]:
    if type(binding) is not RemoteResultBinding:
        raise _deny()
    result = asdict(binding)
    job = result.pop('job_public_id')
    if type(job) is not str or len(job) != 36 or str(UUID(job)) != job:
        raise _deny()
    if any(type(value) is not str or _HEX.fullmatch(value) is None for value in result.values()):
        raise _deny()
    return {'job_public_id': job, **result}


def _timestamp(value: object) -> datetime:
    if type(value) is not str or len(value) > 40:
        raise _deny()
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise _deny()
    return parsed


def _host(row: object, target: RemoteFactsTarget) -> RemoteLinuxFacts:
    if type(row) is not dict or set(row) != {field.name for field in fields(RemoteLinuxFacts)}:
        raise _deny()
    if row['asset_id'] != target.asset_id or row['role'] != target.role:
        raise _deny()
    distribution = _text(row['os_distribution'])
    release = _text(row['os_release'])
    manager = _text(row['package_manager'])
    cpu = _integer(row['cpu_count'], minimum=1, maximum=65536)
    memory = _integer(row['memory_mib'], minimum=1, maximum=2**40)
    disk = _integer(row['root_disk_gib'], minimum=0, maximum=(2**63 - 1) // 1024**3)
    available = _integer(row['root_available_gib'], minimum=0, maximum=disk)
    supported = (distribution, release) in SUPPORTED_OPERATING_SYSTEMS and (
        (distribution == 'Ubuntu' and manager == 'apt')
        or (distribution == 'OracleLinux' and manager in ('dnf', 'dnf5', 'yum'))
    )
    sufficient = cpu >= 2 and memory >= 4096 and disk >= 40
    if row['os_supported'] is not supported or row['capacity_sufficient'] is not sufficient:
        raise _deny()
    return RemoteLinuxFacts(
        asset_id=target.asset_id,
        role=target.role,
        os_distribution=distribution,
        os_release=release,
        kernel=_text(row['kernel']),
        architecture=_text(row['architecture']),
        package_manager=manager,
        python_version=_text(row['python_version']),
        cpu_count=cpu,
        memory_mib=memory,
        root_disk_gib=disk,
        root_available_gib=available,
        effective_user_id=_integer(row['effective_user_id'], minimum=0, maximum=2**32 - 1),
        os_supported=supported,
        capacity_sufficient=sufficient,
    )


def _facts(summary: object, targets: tuple[RemoteFactsTarget, ...]) -> RemoteFactsReview:
    expected = _qualified_targets(targets)
    if type(summary) is not dict or type(summary.get('hosts')) is not list or len(summary['hosts']) != 3:
        raise _deny()
    review = RemoteFactsReview(
        tuple(_host(row, expected[alias]) for row, alias in zip(summary['hosts'], sorted(expected), strict=True))
    )
    if canonical_statement(summary) != canonical_statement(review.committed_summary()):
        raise _deny()
    return review


def verify_remote_result_handoff(
    wire: bytes,
    *,
    binding: RemoteResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    verification_key: Ed25519PublicKey,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
) -> RemoteResultReview:
    """Authenticate one exact partial result, never authorize or consume it.

    Trusted internal caller supplies fresh canonical scope, independently
    resolved runtime key and job time window. A valid signature is not proof
    of remote cessation; repeated verification is intentionally stateless.
    """
    try:
        if type(wire) is not bytes or not 0 < len(wire) <= _MAX_BYTES:
            raise _deny()
        if any(
            not isinstance(value, datetime) or value.utcoffset() is None for value in (not_before, not_after, now)
        ):
            raise _deny()
        envelope = json.loads(wire)
        if type(envelope) is not dict or set(envelope) != {'payload', 'signature'}:
            raise _deny()
        if canonical_statement(envelope) != wire:
            raise _deny()
        payload, signature = envelope['payload'], envelope['signature']
        if (
            type(payload) is not dict
            or set(payload) != {'schema', 'binding', 'issued_at', 'expires_at', 'facts'}
            or payload['schema'] != _SCHEMA
            or canonical_statement({'binding': payload['binding']}) != canonical_statement({'binding': _binding(binding)})
            or type(signature) is not str
            or _SIGNATURE.fullmatch(signature) is None
        ):
            raise _deny()
        issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
        if not (
            not_before <= issued <= now < expires <= not_after
            and timedelta(0) < expires - issued <= _MAX_VALIDITY
            and verify_statement(
                canonical_statement(payload),
                issued_at=issued,
                expires_at=expires,
                signature=bytes.fromhex(signature),
                verification_key=verification_key,
                now=now,
            )
        ):
            raise _deny()
        review = _facts(payload['facts'], targets)
        return RemoteResultReview(sha256(wire).hexdigest(), review, expires)
    except Exception:
        raise _deny() from None
