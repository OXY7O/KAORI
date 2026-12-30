"""Independent console evidence candidate for SSH host trust (#5185).

The deployment owner provides a restricted, read-only authority mount separate
from the Secrets issuer authority. No caller-selected key/path, SSH, TOFU,
active trust writer or execution permit.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import (
    canonical_statement,
    verify_statement,
)
from app.infrastructure_automation.host_enrollment import host_revision
from app.infrastructure_automation.ssh_host_key import qualify_ed25519_host_key
from app.models.automation import AutomationHostAccessBinding, AutomationInventoryAssignment
from app.security.authority_files import read_authority_file

_AUTHORITY_DIR = Path('/run/kaori/ssh-trust-authority')
_DIGEST = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')
_MAX_VALIDITY = timedelta(hours=24)
_MAX_GENERATIONS = 32
_RENEWAL_NAME = re.compile(r'console-renewal-[a-f0-9]{64}\.json')
_RENEWAL_SCHEMA = 'kaori.automation.ssh_console_evidence.v2'


@dataclass(frozen=True, slots=True, repr=False)
class ConsoleTarget:
    connection_id: int
    assignment_id: int
    host_id: str
    host_revision: str
    reference_fingerprint: str
    address: str
    ssh_port: int
    host_key_digest: str
    revision_number: int
    requested_by_user_id: int
    verified_by_user_id: int


@dataclass(frozen=True, slots=True, repr=False)
class ConsoleEvidence:
    target: ConsoleTarget
    public_key: str
    evidence_ref: str
    verified_at: datetime
    expires_at: datetime
    request_ref: str | None = None


def console_target(
    assignment: AutomationInventoryAssignment,
    binding: AutomationHostAccessBinding,
    *,
    revision_number: int,
    requester_id: int,
    verifier_id: int,
) -> ConsoleTarget | None:
    """Build exact target from canonical records, never from browser fields."""
    if (
        any(type(value) is not int or value <= 0 for value in (revision_number, requester_id, verifier_id))
        or verifier_id in (requester_id, binding.recorded_by_user_id)
        or type(assignment.id) is not int
        or assignment.id <= 0
        or type(assignment.integration_instance_id) is not int
        or assignment.integration_instance_id <= 0
        or assignment.enabled is not True
        or binding.assignment_id != assignment.id
        or assignment.host.id != assignment.host_id
        or assignment.host.lifecycle_status != 'registered'
        or binding.host_revision != host_revision(assignment)
        or _DIGEST.fullmatch(binding.reference_fingerprint) is None
        or re.fullmatch(r'sha256:[a-f0-9]{64}', binding.host_key_digest) is None
    ):
        return None
    return ConsoleTarget(
        assignment.integration_instance_id,
        assignment.id,
        assignment.host_id,
        binding.host_revision,
        binding.reference_fingerprint,
        assignment.host.address,
        assignment.host.ssh_port,
        binding.host_key_digest,
        revision_number,
        requester_id,
        verifier_id,
    )


def console_evidence_name(target: ConsoleTarget) -> str:
    digest = sha256(canonical_statement({'target': asdict(target)})).hexdigest()
    return f'console-{digest}.json'


def console_renewal_name(target: ConsoleTarget, previous_ref: str) -> str:
    if (
        not isinstance(target, ConsoleTarget)
        or not isinstance(previous_ref, str)
        or re.fullmatch(r'sha256:[a-f0-9]{64}', previous_ref) is None
    ):
        raise ValueError('Exact console predecessor required.')
    digest = sha256(canonical_statement({'target': asdict(target), 'previous_ref': previous_ref})).hexdigest()
    return f'console-renewal-{digest}.json'


def _read_console_file(name: str) -> bytes | None:
    if (
        name != 'root.pub'
        and re.fullmatch(r'console-[a-f0-9]{64}\.json', name) is None
        and _RENEWAL_NAME.fullmatch(name) is None
    ):
        return None
    return read_authority_file(_AUTHORITY_DIR, name)


def _utc_time(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        return None
    return result if result.utcoffset() == timedelta(0) and result.isoformat() == value else None


def _historical_evidence(target, pin, raw, *, now, previous_ref=None):
    """Verify immutable history at its own signed timestamp, never authorize from history."""
    if raw is None:
        return None
    try:
        issued = _utc_time(json.loads(raw)['payload']['verified_at'])
        if issued is None or issued > now:
            return None
        return qualify_console_artifact(target, pin, raw, now=issued, previous_ref=previous_ref)
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


def _complete_renewal(raw, pin, *, read, now):
    """Every independently signed sibling must be present before use of any successor."""
    try:
        value = json.loads(raw)['payload']
        members = value['members']
        seen = set()
        for name in members:
            sibling = read(name)
            if sibling is None:
                return False
            body = json.loads(sibling)['payload']
            target = ConsoleTarget(**body['target'])
            if (
                target.assignment_id in seen
                or target.connection_id != value['target']['connection_id']
                or target.verified_by_user_id != value['target']['verified_by_user_id']
                or console_renewal_name(target, body['previous_ref']) != name
                or any(
                    body[k] != value[k] for k in ('request_ref', 'batch_ref', 'members', 'verified_at', 'expires_at')
                )
                or _historical_evidence(target, pin, sibling, now=now, previous_ref=body['previous_ref']) is None
            ):
                return False
            seen.add(target.assignment_id)
        return len(seen) == len(members)
    except (TypeError, ValueError, KeyError, AttributeError):
        return False


def console_evidence_history(target: ConsoleTarget, *, now: datetime, read=None):
    """Return qualified immutable generations, empty if absent, None on inconsistent history.

    Only the last complete generation can confer current evidence. Historic
    qualification is strictly for predecessor binding and never grants trust.
    """
    if not isinstance(target, ConsoleTarget) or not isinstance(now, datetime) or now.utcoffset() is None:
        return None
    read = _read_console_file if read is None else read
    pin = read('root.pub')
    raw = read(console_evidence_name(target))
    if raw is None:
        return ()
    first = _historical_evidence(target, pin, raw, now=now)
    if first is None:
        return None
    result = [first]
    while True:
        previous = result[-1]
        name = console_renewal_name(target, previous.evidence_ref)
        raw = read(name)
        if raw is None:
            return tuple(result)
        if len(result) >= _MAX_GENERATIONS:
            return None
        successor = _historical_evidence(target, pin, raw, now=now, previous_ref=previous.evidence_ref)
        if (
            successor is None
            or successor.verified_at < previous.expires_at
            or not _complete_renewal(raw, pin, read=read, now=now)
        ):
            return None
        result.append(successor)


def console_history_can_renew(history) -> bool:
    return history is not None and 0 < len(history) < _MAX_GENERATIONS


def resolve_console_evidence(target: ConsoleTarget, *, now: datetime) -> ConsoleEvidence | None:
    """Return only the latest complete, currently valid independently signed evidence."""
    history = console_evidence_history(target, now=now)
    return history[-1] if history and history[-1].verified_at <= now < history[-1].expires_at else None


def qualify_console_artifact(
    target: ConsoleTarget, pin: bytes | None, raw: bytes | None, *, now: datetime, previous_ref: str | None = None
) -> ConsoleEvidence | None:
    """Shared exact detached public-envelope verifier; no storage or signing authority."""
    if (
        not isinstance(target, ConsoleTarget)
        or not isinstance(now, datetime)
        or now.utcoffset() is None
        or not isinstance(pin, bytes)
        or not isinstance(raw, bytes)
        or not 0 < len(pin) <= 65
        or not 0 < len(raw) <= 16384
    ):
        return None
    try:
        pin_text = pin.decode('ascii').strip()
        envelope = json.loads(raw)
        if _DIGEST.fullmatch(pin_text) is None or not isinstance(envelope, dict):
            return None
        if set(envelope) != {'payload', 'signature'} or canonical_statement(envelope) != raw.strip():
            return None
        payload, signature = envelope['payload'], envelope['signature']
        if not isinstance(payload, dict) or not isinstance(signature, str) or _SIGNATURE.fullmatch(signature) is None:
            return None
        fields = {
            'schema',
            'state',
            'target',
            'source_kind',
            'console_asset_ref',
            'public_key',
            'verified_at',
            'expires_at',
        }
        if previous_ref is not None:
            fields |= {'previous_ref', 'request_ref', 'batch_ref', 'members'}
            if (
                set(payload) != fields
                or payload['previous_ref'] != previous_ref
                or re.fullmatch(r'sha256:[a-f0-9]{64}', previous_ref) is None
                or any(
                    type(payload[k]) is not str or _DIGEST.fullmatch(payload[k]) is None
                    for k in ('request_ref', 'batch_ref')
                )
                or type(payload['members']) is not list
                or not 0 < len(payload['members']) <= 32
                or any(type(n) is not str or _RENEWAL_NAME.fullmatch(n) is None for n in payload['members'])
                or payload['members'] != sorted(set(payload['members']))
                or console_renewal_name(target, previous_ref) not in payload['members']
            ):
                return None
        if set(payload) != fields:
            return None
        if (
            payload['schema']
            != (_RENEWAL_SCHEMA if previous_ref is not None else 'kaori.automation.ssh_console_evidence.v1')
            or payload['state'] != 'active'
            or payload['source_kind'] != 'independent_console'
            or canonical_statement({'target': payload['target']}) != canonical_statement({'target': asdict(target)})
            or not isinstance(payload['console_asset_ref'], str)
            or _DIGEST.fullmatch(payload['console_asset_ref']) is None
            or not isinstance(payload['public_key'], str)
        ):
            return None
        verified, expires = _utc_time(payload['verified_at']), _utc_time(payload['expires_at'])
        key = qualify_ed25519_host_key(payload['public_key'], expected_digest=target.host_key_digest)
        if (
            verified is None
            or expires is None
            or key is None
            or not verified <= now < expires
            or not timedelta(0) < expires - verified <= _MAX_VALIDITY
            or not verify_statement(
                canonical_statement(payload),
                issued_at=verified,
                expires_at=expires,
                signature=bytes.fromhex(signature),
                verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(pin_text)),
                now=now,
            )
        ):
            return None
        host_key = serialization.load_ssh_public_key(key.public_key.encode('ascii'))
        if not isinstance(host_key, Ed25519PublicKey) or host_key.public_bytes_raw().hex() == pin_text:
            # The host itself must not be its own independent console authority.
            return None
        return ConsoleEvidence(
            target,
            key.public_key,
            'sha256:' + sha256(raw.strip()).hexdigest(),
            verified,
            expires,
            payload.get('request_ref'),
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return None
