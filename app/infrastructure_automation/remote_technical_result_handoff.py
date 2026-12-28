"""Signed private technical observations, never a full preflight or result commit.

No live keys, authority selection, JobExecution mutation or replay consumption.
A future owner must independently verify and consume the exact current attempt.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_technical_observations import (
    normalize_technical_observations,
    normalize_technical_prerequisites,
)
from app.infrastructure_automation.remote_technical_result_binding import (
    TechnicalResultBinding,
    technical_targets_fingerprint,
)
from app.infrastructure_automation.remote_technical_result_key import (
    qualify_attempt_window,
    verify_technical_key_receipt,
)
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalHost, RemoteTechnicalReview
from app.infrastructure_automation.source import AutomationPilotDenied

_SCHEMA = 'kaori.automation.technical_observation_handoff.v1'
_SIGNATURE = re.compile(r'[a-f0-9]{128}')
_MAX_WIRE = 131072
_FLAGS = {'full_preflight_verified': False, 'execution_authorized': False, 'mutation_authorized': False}


@dataclass(frozen=True, slots=True, repr=False)
class TechnicalResultReview:
    fingerprint: str
    receipt_fingerprint: str
    review: RemoteTechnicalReview
    expires_at: datetime
    full_preflight_verified: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Technical observation handoff is unavailable or unqualified')


def _summary(review: RemoteTechnicalReview) -> dict[str, object]:
    if (
        type(review) is not RemoteTechnicalReview
        or any(getattr(review, key) is not False for key in _FLAGS)
        or type(review.hosts) is not tuple
        or len(review.hosts) != 3
        or any(type(host) is not RemoteTechnicalHost for host in review.hosts)
    ):
        raise _deny()
    return {
        **_FLAGS,
        'hosts': [
            {
                'asset_id': host.asset_id,
                'role': host.role,
                'network': host.network,
                'clock': host.clock,
                'effective_uid': host.effective_uid,
                'prerequisites': host.prerequisites,
            }
            for host in review.hosts
        ],
    }


def _host(value: object, target: RemoteFactsTarget) -> RemoteTechnicalHost:
    if (
        type(value) is not dict
        or set(value) != {'asset_id', 'role', 'network', 'clock', 'effective_uid', 'prerequisites'}
        or value['asset_id'] != target.asset_id
        or value['role'] != target.role
        or type(value['network']) is not dict
        or set(value['network']) != {'asset_id', 'interfaces', 'routes'}
        or value['network']['asset_id'] != target.asset_id
        or type(value['prerequisites']) is not dict
    ):
        raise _deny()
    first = normalize_technical_observations(
        {
            **_FLAGS,
            'changed': False,
            'observations_contract': 'linux.remote_preflight.technical_observations.v1',
            'interfaces': value['network']['interfaces'],
            'routes': value['network']['routes'],
            'clock': value['clock'],
            'effective_uid': value['effective_uid'],
        }
    )
    prerequisites = normalize_technical_prerequisites(
        {
            **value['prerequisites'],
            **_FLAGS,
            'changed': False,
            'prerequisites_contract': 'linux.remote_preflight.technical_prerequisites.v1',
        }
    )
    return RemoteTechnicalHost(
        target.asset_id,
        target.role,
        canonical_statement(
            {'asset_id': target.asset_id, 'interfaces': first['interfaces'], 'routes': first['routes']}
        ),
        canonical_statement(first['clock']),
        first['effective_uid'],
        canonical_statement(prerequisites),
    )


def _review(summary: object, targets: tuple[RemoteFactsTarget, ...]) -> RemoteTechnicalReview:
    expected = _qualified_targets(targets)
    if (
        type(summary) is not dict
        or set(summary) != set(_FLAGS) | {'hosts'}
        or any(summary[key] is not False for key in _FLAGS)
        or type(summary['hosts']) is not list
        or len(summary['hosts']) != 3
    ):
        raise _deny()
    review = RemoteTechnicalReview(
        tuple(_host(row, expected[alias]) for row, alias in zip(summary['hosts'], sorted(expected), strict=True))
    )
    if canonical_statement(_summary(review)) != canonical_statement(summary):
        raise _deny()
    return review


def _check_binding(binding: TechnicalResultBinding, targets: tuple[RemoteFactsTarget, ...]) -> dict[str, object]:
    if type(binding) is not TechnicalResultBinding or binding.targets_fingerprint != technical_targets_fingerprint(
        targets
    ):
        raise _deny()
    return binding.statement()


def _verified_result(
    wire: bytes,
    *,
    binding: TechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    key: Ed25519PublicKey,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
) -> tuple[RemoteTechnicalReview, datetime]:
    qualify_attempt_window(not_before, not_after, now)
    if type(wire) is not bytes or not 0 < len(wire) <= _MAX_WIRE:
        raise _deny()
    envelope = json.loads(wire)
    if type(envelope) is not dict or set(envelope) != {'payload', 'signature'} or canonical_statement(envelope) != wire:
        raise _deny()
    payload, signature = envelope['payload'], envelope['signature']
    if (
        type(payload) is not dict
        or set(payload) != {'schema', 'binding', 'issued_at', 'expires_at', 'observations'}
        or payload['schema'] != _SCHEMA
        or canonical_statement({'binding': payload['binding']})
        != canonical_statement({'binding': _check_binding(binding, targets)})
        or type(signature) is not str
        or _SIGNATURE.fullmatch(signature) is None
    ):
        raise _deny()
    issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
    if not not_before <= issued <= now < expires <= not_after or not verify_statement(
        canonical_statement(payload),
        issued_at=issued,
        expires_at=expires,
        signature=bytes.fromhex(signature),
        verification_key=key,
        now=now,
    ):
        raise _deny()
    return _review(payload['observations'], targets), expires


def build_technical_result_handoff(
    review: RemoteTechnicalReview,
    *,
    binding: TechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    sign: Callable[[bytes], bytes],
    verification_key: Ed25519PublicKey,
    issued_at: datetime,
    expires_at: datetime,
) -> bytes:
    """Build using a supplied isolated signer; this does not issue a key or receipt."""
    try:
        qualify_attempt_window(issued_at, expires_at, issued_at)
        summary = _summary(review)
        _review(summary, targets)
        payload = {
            'schema': _SCHEMA,
            'binding': _check_binding(binding, targets),
            'issued_at': issued_at.astimezone(UTC).isoformat(),
            'expires_at': expires_at.astimezone(UTC).isoformat(),
            'observations': summary,
        }
        signature = sign(canonical_statement(payload))
        if type(signature) is not bytes or len(signature) != 64:
            raise _deny()
        wire = canonical_statement({'payload': payload, 'signature': signature.hex()})
        _verified_result(
            wire,
            binding=binding,
            targets=targets,
            key=verification_key,
            not_before=issued_at,
            not_after=expires_at,
            now=issued_at,
        )
        return wire
    except Exception:
        raise _deny() from None


def verify_technical_result_handoff(
    wire: bytes,
    *,
    binding: TechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    root_key: Ed25519PublicKey,
    receipt_wire: bytes,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
) -> TechnicalResultReview:
    """Verify receipt and signed private result against independently supplied scope."""
    try:
        receipt = verify_technical_key_receipt(
            receipt_wire,
            binding=binding,
            root_key=root_key,
            not_before=not_before,
            not_after=not_after,
            now=now,
        )
        review, expires = _verified_result(
            wire,
            binding=binding,
            targets=targets,
            key=Ed25519PublicKey.from_public_bytes(receipt.result_key),
            not_before=max(not_before, receipt.issued_at),
            not_after=min(not_after, receipt.expires_at),
            now=now,
        )
        return TechnicalResultReview(sha256(wire).hexdigest(), receipt.fingerprint, review, expires)
    except Exception:
        raise _deny() from None
