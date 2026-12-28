"""Private joined result: one signature over a fresh three-host observation batch.

No key issuance, worker launch, canonical commit, or execution admission.
The caller must independently resolve the current attempt and exact targets.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_stream import (
    CombinedTechnicalHost,
    CombinedTechnicalReview,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, RemoteLinuxFacts, _qualified_targets
from app.infrastructure_automation.remote_result_handoff import _host as _facts_host
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_technical_result_binding import technical_targets_fingerprint
from app.infrastructure_automation.remote_technical_result_handoff import _host as _technical_host
from app.infrastructure_automation.remote_technical_result_key import qualify_attempt_window
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalHost
from app.infrastructure_automation.source import AutomationPilotDenied

_SCHEMA = 'kaori.automation.combined_technical_observation_handoff.v1'
_SIGNATURE = re.compile(r'[a-f0-9]{128}')
_MAX_WIRE = 147456
_FLAGS = {'full_preflight_verified': False, 'execution_authorized': False, 'mutation_authorized': False}


@dataclass(frozen=True, slots=True, repr=False)
class CombinedTechnicalResultReview:
    fingerprint: str
    receipt_fingerprint: str
    review: CombinedTechnicalReview
    expires_at: datetime
    full_preflight_verified: bool = False
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Combined technical result is unavailable or unqualified')


def _check_binding(binding: CombinedTechnicalResultBinding, targets: tuple[RemoteFactsTarget, ...]) -> dict:
    if type(
        binding
    ) is not CombinedTechnicalResultBinding or binding.targets_fingerprint != technical_targets_fingerprint(targets):
        raise _deny()
    return binding.statement()


def _summary(review: CombinedTechnicalReview) -> dict:
    if (
        type(review) is not CombinedTechnicalReview
        or any(getattr(review, key) is not False for key in _FLAGS)
        or type(review.hosts) is not tuple
        or len(review.hosts) != 3
    ):
        raise _deny()
    rows = []
    for item in review.hosts:
        if (
            type(item) is not CombinedTechnicalHost
            or type(item.facts) is not RemoteLinuxFacts
            or type(item.technical) is not RemoteTechnicalHost
            or item.facts.asset_id != item.technical.asset_id
            or item.facts.role != item.technical.role
            or item.facts.effective_user_id != item.technical.effective_uid
        ):
            raise _deny()
        host = item.technical
        rows.append(
            {
                'facts': asdict(item.facts),
                'technical': {
                    'asset_id': host.asset_id,
                    'role': host.role,
                    'network': host.network,
                    'clock': host.clock,
                    'effective_uid': host.effective_uid,
                    'prerequisites': host.prerequisites,
                },
            }
        )
    return {**_FLAGS, 'hosts': rows}


def _review(summary: object, targets: tuple[RemoteFactsTarget, ...]) -> CombinedTechnicalReview:
    expected = _qualified_targets(targets)
    if (
        type(summary) is not dict
        or set(summary) != set(_FLAGS) | {'hosts'}
        or any(summary[key] is not False for key in _FLAGS)
        or type(summary['hosts']) is not list
        or len(summary['hosts']) != len(expected)
    ):
        raise _deny()
    rows = []
    for row, alias in zip(summary['hosts'], sorted(expected), strict=True):
        if type(row) is not dict or set(row) != {'facts', 'technical'}:
            raise _deny()
        target = expected[alias]
        rows.append(CombinedTechnicalHost(_facts_host(row['facts'], target), _technical_host(row['technical'], target)))
    review = CombinedTechnicalReview(tuple(rows))
    if canonical_statement(_summary(review)) != canonical_statement(summary):
        raise _deny()
    return review


def _verify_result(
    wire: bytes,
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    key: Ed25519PublicKey,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
) -> tuple[CombinedTechnicalReview, datetime]:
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


def build_combined_technical_handoff(
    review: CombinedTechnicalReview,
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    sign: Callable[[bytes], bytes],
    verification_key: Ed25519PublicKey,
    issued_at: datetime,
    expires_at: datetime,
) -> bytes:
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
        _verify_result(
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


def verify_combined_technical_handoff(
    wire: bytes,
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    root_key: Ed25519PublicKey,
    receipt_wire: bytes,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
) -> CombinedTechnicalResultReview:
    try:
        receipt = verify_combined_technical_key_receipt(
            receipt_wire,
            binding=binding,
            root_key=root_key,
            not_before=not_before,
            not_after=not_after,
            now=now,
        )
        review, expires = _verify_result(
            wire,
            binding=binding,
            targets=targets,
            key=Ed25519PublicKey.from_public_bytes(receipt.result_key),
            not_before=max(not_before, receipt.issued_at),
            not_after=min(not_after, receipt.expires_at),
            now=now,
        )
        return CombinedTechnicalResultReview(sha256(wire).hexdigest(), receipt.fingerprint, review, expires)
    except Exception:
        raise _deny() from None
