"""Provider-owned effective DNS policy qualification for the combined operation.

A policy is not DNS observation or execution admission. Only separately
approved immutable owner readback can establish DNS requirements; the
browser, fact result, worker arguments and repository defaults cannot.
No DNS request, native signer, mount or provider mutation is performed.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256
from ipaddress import IPv4Address
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_technical_context import (
    TechnicalDnsRequirement,
    TechnicalReviewContext,
    validated_technical_dns_rows,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from app.security.authority_files import list_authority_files, read_authority_file

_POLICY_MOUNT = Path('/run/kaori/combined-provider-dns-policy')
_SCHEMA = 'kaori.automation.combined_provider_dns_policy.v1'
_SIGNATURE = re.compile(r'[a-f0-9]{128}')


@dataclass(frozen=True, slots=True, repr=False)
class QualifiedCombinedDnsPolicy:
    context: TechnicalReviewContext
    expires_at: datetime
    policy_fingerprint: str


def _deny():
    return AutomationPilotDenied('Provider-owned combined DNS policy unavailable or unqualified')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedDnsPolicyReview:
    """Exact unsigned policy review; not a provider signature or authorization."""

    statement: bytes
    fingerprint: str
    execution_authorized: bool = False
    mutation_authorized: bool = False


def prepare_combined_dns_policy_review(*, read_context, read_provider_policy, issued_at, expires_at, clock):
    """Derive public canonical policy bytes from independently authenticated readers.

    The protected caller must read the current base target and source-owner
    policy from their established authorities. No resolver observation, user
    input, repository default or self-reported policy is promoted here.
    This function does not approve, sign, publish or initiate a request.
    """
    try:
        now = clock()
        target = read_context()
        provider = read_provider_policy()
        if type(target) is not tuple or len(target) != 3 or type(provider) is not tuple or len(provider) != 2:
            raise _deny()
        base_context, targets, scope_expires_at = target
        policy_ref, requirements = provider
        if (
            type(base_context) is not TechnicalReviewContext
            or base_context.dns_policy_ref is not None
            or base_context.dns_requirements != ()
            or type(targets) is not tuple
            or not _digest(policy_ref)
            or any(type(v) is not datetime for v in (issued_at, expires_at, scope_expires_at, now))
            or any(_timestamp(v.isoformat()) != v for v in (issued_at, expires_at, scope_expires_at, now))
            or not issued_at <= now < expires_at <= scope_expires_at
        ):
            raise _deny()
        reference = base_context.fingerprint(targets)
        rows = validated_technical_dns_rows(policy_ref, requirements, set(base_context.inventory()))
        if any(row['expected_ipv4'] is not None and IPv4Address(row['expected_ipv4']).is_loopback for row in rows):
            raise _deny()
        statement = canonical_statement(
            {
                'schema': _SCHEMA,
                'purpose': 'independently_reviewed_provider_dns_policy',
                'connection_id': base_context.connection_id,
                'base_context_fingerprint': reference,
                'provider_policy_ref': policy_ref,
                'requirements': rows,
                'issued_at': issued_at.isoformat(),
                'expires_at': expires_at.isoformat(),
                'execution_authorized': False,
                'mutation_authorized': False,
            }
        )
        if not 0 < len(statement) <= 16000 or read_context() != target or read_provider_policy() != provider:
            raise _deny()
        latest = clock()
        if type(latest) is not datetime or _timestamp(latest.isoformat()) != latest or not now <= latest < expires_at:
            raise _deny()
        return CombinedDnsPolicyReview(statement, sha256(statement).hexdigest())
    except Exception:
        raise _deny() from None


def read_approved_combined_dns_policy_statement(review, *, read_approval, **ports):
    """Expose exact approved bytes to a narrow native DNS policy custodian.

    The approval reader is the protected committed owner/checker authority,
    never a fingerprint echoed from the UI. Rebuild before and after reading
    that decision, then check the decision and time once more. A protected
    signer must independently requalify this contract immediately before and
    after signing in its current authority context; this is not a commit or
    a lease. Missing/changing/revoked decisions remain held, no retry.
    """
    try:
        started = ports['clock']()
        if (
            type(started) is not datetime
            or _timestamp(started.isoformat()) != started
            or not ports['issued_at'] <= started < ports['expires_at']
        ):
            raise _deny()
        if (
            type(review) is not CombinedDnsPolicyReview
            or review.execution_authorized is not False
            or review.mutation_authorized is not False
            or prepare_combined_dns_policy_review(**ports) != review
            or read_approval() != review.fingerprint
            or prepare_combined_dns_policy_review(**ports) != review
            or read_approval() != review.fingerprint
            or prepare_combined_dns_policy_review(**ports) != review
            or read_approval() != review.fingerprint
        ):
            raise _deny()
        finished = ports['clock']()
        if (
            type(finished) is not datetime
            or _timestamp(finished.isoformat()) != finished
            or not started <= finished < ports['expires_at']
        ):
            raise _deny()
        return review.statement
    except Exception:
        raise _deny() from None


def qualify_combined_dns_policy(
    wire: bytes,
    *,
    root_public_key: bytes,
    expected_fingerprint: str,
    base_context: TechnicalReviewContext,
    targets: tuple[RemoteFactsTarget, ...],
    scope_expires_at: datetime,
    now: datetime,
) -> QualifiedCombinedDnsPolicy:
    try:
        if (
            type(base_context) is not TechnicalReviewContext
            or base_context.dns_policy_ref is not None
            or base_context.dns_requirements != ()
            or type(wire) is not bytes
            or not 0 < len(wire) <= 16384
            or not _digest(expected_fingerprint)
            or sha256(wire).hexdigest() != expected_fingerprint
            or type(root_public_key) is not bytes
            or len(root_public_key) != 32
        ):
            raise _deny()
        reference = base_context.fingerprint(targets)
        envelope = json.loads(wire)
        if (
            type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != wire
        ):
            raise _deny()
        payload, signature = envelope['payload'], envelope['signature']
        if (
            type(payload) is not dict
            or set(payload)
            != {
                'schema',
                'purpose',
                'connection_id',
                'base_context_fingerprint',
                'provider_policy_ref',
                'requirements',
                'issued_at',
                'expires_at',
                'execution_authorized',
                'mutation_authorized',
            }
            or payload['schema'] != _SCHEMA
            or payload['purpose'] != 'independently_reviewed_provider_dns_policy'
            or type(payload['connection_id']) is not int
            or payload['connection_id'] != base_context.connection_id
            or payload['base_context_fingerprint'] != reference
            or not _digest(payload['provider_policy_ref'])
            or payload['execution_authorized'] is not False
            or payload['mutation_authorized'] is not False
            or type(signature) is not str
            or _SIGNATURE.fullmatch(signature) is None
            or type(payload['requirements']) is not list
            or not 1 <= len(payload['requirements']) <= 24
        ):
            raise _deny()
        issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
        if (
            not issued <= now < expires <= scope_expires_at
            or now.utcoffset() is None
            or scope_expires_at.utcoffset() is None
            or not verify_statement(
                canonical_statement(payload),
                issued_at=issued,
                expires_at=expires,
                signature=bytes.fromhex(signature),
                verification_key=Ed25519PublicKey.from_public_bytes(root_public_key),
                now=now,
            )
        ):
            raise _deny()
        requirements = []
        for row in payload['requirements']:
            if type(row) is not dict or set(row) != {'asset_id', 'name', 'expected_ipv4'}:
                raise _deny()
            if row['expected_ipv4'] is not None and IPv4Address(row['expected_ipv4']).is_loopback:
                raise _deny()
            requirements.append(TechnicalDnsRequirement(**row))
        context = replace(base_context, dns_policy_ref=expected_fingerprint, dns_requirements=tuple(requirements))
        # The canonical context rejects malformed, duplicate, foreign, missing
        # member coverage and invalid name/address intent. Require canonical
        # ordering to avoid equivalent but different policy serialization.
        if context._dns(set(context.inventory())) != payload['requirements']:
            raise _deny()
        context.fingerprint(targets)
        return QualifiedCombinedDnsPolicy(context, expires, expected_fingerprint)
    except Exception:
        raise _deny() from None


def _mount_present() -> bool:
    try:
        info = _POLICY_MOUNT.lstat()
    except FileNotFoundError:
        return False
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or _POLICY_MOUNT.resolve(strict=True) != _POLICY_MOUNT
        or not os.statvfs(_POLICY_MOUNT).f_flag & os.ST_RDONLY
    ):
        raise _deny()
    return True


def read_protected_combined_dns_policy(
    *,
    base_context: TechnicalReviewContext,
    targets: tuple[RemoteFactsTarget, ...],
    scope_expires_at: datetime,
    now: datetime,
    expected_root_public_key: bytes | None = None,
    expected_policy_fingerprint: str | None = None,
) -> QualifiedCombinedDnsPolicy | None:
    """Read optional historical policy, or require an exact installed generation.

    The full native controller supplies both independently qualified pins.
    Mere absence is optional only for the legacy partial review path.
    """
    try:
        required = expected_root_public_key is not None or expected_policy_fingerprint is not None
        if required and (
            type(expected_root_public_key) is not bytes
            or len(expected_root_public_key) != 32
            or not _digest(expected_policy_fingerprint)
        ):
            raise _deny()
        if (
            type(base_context) is not TechnicalReviewContext
            or type(base_context.connection_id) is not int
            or base_context.connection_id <= 0
        ):
            raise _deny()
        if not _mount_present():
            if required:
                raise _deny()
            return None
        prefix = f'connection-{base_context.connection_id}-'
        pin_name, policy_name = prefix + 'pin', prefix + 'policy.json'
        names = list_authority_files(_POLICY_MOUNT, prefix, max_matches=2)
        if names is None:
            raise _deny()
        if not names:
            if required:
                raise _deny()
            return None
        if set(names) != {pin_name, policy_name}:
            raise _deny()
        pin = read_authority_file(_POLICY_MOUNT, pin_name, max_bytes=64)
        root = read_authority_file(_POLICY_MOUNT, 'policy-root.pub', max_bytes=32)
        wire = read_authority_file(_POLICY_MOUNT, policy_name)
        if type(pin) is not bytes or type(root) is not bytes or type(wire) is not bytes:
            raise _deny()
        if required and (root != expected_root_public_key or pin != expected_policy_fingerprint.encode('ascii')):
            raise _deny()
        result = qualify_combined_dns_policy(
            wire,
            root_public_key=root,
            expected_fingerprint=pin.decode('ascii'),
            base_context=base_context,
            targets=targets,
            scope_expires_at=scope_expires_at,
            now=now,
        )
        if (
            read_authority_file(_POLICY_MOUNT, pin_name, max_bytes=64) != pin
            or read_authority_file(_POLICY_MOUNT, 'policy-root.pub', max_bytes=32) != root
            or read_authority_file(_POLICY_MOUNT, policy_name) != wire
            or list_authority_files(_POLICY_MOUNT, prefix, max_matches=2) != names
            or not _mount_present()
        ):
            raise _deny()
        return result
    except Exception:
        raise _deny() from None


_DNS_FIELDS = frozenset({'dns_policy_ref', 'dns_requirements'})


def encode_combined_dns_correlation(
    dns_policy_ref: str | None,
    requirements: tuple[TechnicalDnsRequirement, ...],
    targets: tuple[RemoteFactsTarget, ...],
) -> dict:
    """Only correlation travels on the worker wire, never provider authority."""
    rows = validated_technical_dns_rows(dns_policy_ref, requirements, {t.asset_id for t in targets})
    return {'dns_policy_ref': dns_policy_ref, 'dns_requirements': rows} if rows else {}


def decode_combined_dns_correlation(obj: dict, targets: tuple[RemoteFactsTarget, ...]):
    if not (set(obj) & _DNS_FIELDS):
        return None, ()
    if not _DNS_FIELDS.issubset(obj) or type(obj['dns_requirements']) is not list:
        raise _deny()
    requirements = tuple(
        TechnicalDnsRequirement(**row)
        for row in obj['dns_requirements']
        if type(row) is dict and set(row) == {'asset_id', 'name', 'expected_ipv4'}
    )
    ref = obj['dns_policy_ref']
    if len(requirements) != len(obj['dns_requirements']) or encode_combined_dns_correlation(
        ref, requirements, targets
    ) != {name: obj[name] for name in _DNS_FIELDS}:
        raise _deny()
    return ref, requirements
