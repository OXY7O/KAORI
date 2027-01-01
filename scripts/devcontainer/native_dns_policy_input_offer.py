"""Exact public DNS policy input offer and unsigned owner declaration.

The offer identifies an already selected source/custody/deployment, never
approves or dispatches anything. Explicit expected rows are authored by the
authenticated source owner; independent Checker approval is a separate
protected application decision. Observed resolver values are no substitute.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer.combined_native_review_offer import qualify_deployment_context
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _hex, _scope, _utc

SCHEMA = 'kaori.automation.native_dns_policy_input_offer.v1'
PURPOSE = 'review-native-provider-dns-policy'
FILE = 'dns-policy-input.json'
LIMIT = 4096
FLAGS = ('execution_authorized', 'mutation_authorized', 'full_preflight_verified')
BASIS = {
    'scope',
    'registration_fingerprint',
    'catalog_fingerprint',
    'owner_public_key',
    'source_public_key',
    'source_authority_ref',
    'source_fingerprint',
    'custody_fingerprint',
    'prior_custody_fingerprint',
    'dns_policy_root',
}
FIELDS = BASIS | {
    'schema',
    'purpose',
    'deployment_ref',
    'deployment_evidence_ref',
    'source_owner_id',
    'checker_id',
    'base_context_fingerprint',
    'targets',
    'issued_at',
    'expires_at',
    *FLAGS,
}


def _deny():
    return ValueError('Native DNS policy input review unavailable or changed')


def qualify_target_rows(rows):
    """Pure stdlib qualification for the protected portable operator."""
    if (
        type(rows) is not list
        or len(rows) != 3
        or any(type(row) is not dict or set(row) != {'alias', 'asset_id', 'role'} for row in rows)
        or any(
            type(row['alias']) is not str
            or re.fullmatch(r'kaori-[1-9][0-9]{0,18}', row['alias']) is None
            or type(row['asset_id']) is not str
            or re.fullmatch(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', row['asset_id']) is None
            for row in rows
        )
        or len({row['alias'] for row in rows}) != 3
        or len({row['asset_id'] for row in rows}) != 3
        or sum(row['role'] == 'control_plane' for row in rows) != 1
        or sum(row['role'] == 'worker' for row in rows) != 2
    ):
        raise _deny()
    return rows


def _targets(rows):
    from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets

    targets = tuple(RemoteFactsTarget(**row) for row in qualify_target_rows(rows))
    _qualified_targets(targets)
    return targets


def parse_input_offer(raw, *, now):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= LIMIT:
            raise _deny()
        value = json.loads(raw)
        if (
            type(value) is not dict
            or set(value) != FIELDS
            or canonical(value) != raw
            or value['schema'] != SCHEMA
            or value['purpose'] != PURPOSE
            or any(value[f] is not False for f in FLAGS)
            or not all(_hex(value[k]) for k in BASIS - {'scope'})
            or not all(
                _hex(value[k]) for k in ('base_context_fingerprint', 'deployment_ref', 'deployment_evidence_ref')
            )
            or not all(type(value[k]) is int and 0 < value[k] <= 2147483647 for k in ('source_owner_id', 'checker_id'))
            or value['source_owner_id'] == value['checker_id']
            or len({value['owner_public_key'], value['source_public_key'], value['dns_policy_root']}) != 3
            or type(now) is not datetime
            or now.utcoffset() != timedelta(0)
            or not _utc(value['issued_at'])
            <= now
            < _utc(value['expires_at'])
            <= _utc(value['issued_at']) + timedelta(minutes=15)
        ):
            raise _deny()
        _scope(value['scope'])
        qualify_target_rows(value['targets'])
        return value
    except Exception:
        raise _deny() from None


def build_input_offer_from_base_packet(*, basis, packet, issued_at, expires_at, now):
    """Pure public projection of an independently read protected App packet."""
    from scripts.devcontainer.native_dns_base_context import qualify_base_context

    try:
        if type(basis) is not dict or set(basis) != BASIS or not issued_at <= now < expires_at:
            raise _deny()
        scope = basis['scope']
        deployment = qualify_deployment_context(packet['deployment'], scope=scope, now=now)
        packet = qualify_base_context(packet, scope=scope, deployment=deployment, now=now)
        if expires_at > _utc(packet['expires_at']):
            raise _deny()
        raw = canonical(
            dict(
                basis,
                schema=SCHEMA,
                purpose=PURPOSE,
                deployment_ref=deployment['deployment_ref'],
                deployment_evidence_ref=deployment['deployment_evidence_ref'],
                source_owner_id=deployment['source_owner_id'],
                checker_id=deployment['checker_id'],
                base_context_fingerprint=packet['fingerprint'],
                targets=packet['targets'],
                issued_at=issued_at.isoformat(),
                expires_at=expires_at.isoformat(),
                **{flag: False for flag in FLAGS},
            )
        )
        parse_input_offer(raw, now=now)
        return raw
    except Exception:
        raise _deny() from None


def build_input_offer(*, basis, deployment, base_context, targets, scope_expires_at, issued_at, expires_at, now):
    """Host derives only public offer after exact registration/native/source readback."""
    from scripts.devcontainer.native_dns_base_context import build_base_context

    packet = build_base_context(
        scope=basis['scope'],
        deployment=deployment,
        context=base_context,
        targets=targets,
        expires_at=scope_expires_at,
        now=now,
    )
    return build_input_offer_from_base_packet(
        basis=basis, packet=packet, issued_at=issued_at, expires_at=expires_at, now=now
    )


@dataclass(frozen=True, slots=True, repr=False)
class NativeDnsPolicyDeclaration:
    offer_fingerprint: str
    provider_policy_ref: str
    provider_policy_reference: str
    review: object
    wire: bytes
    fingerprint: str


def prepare_declaration(raw, *, provider_policy_reference, rows, base_context, targets, scope_expires_at, now):
    """Canonical unsigned declaration for the exact currently offered source.

    The app must bind this explicit provider-owner declaration to a fresh
    authenticated Maker and independently committed Checker. This function
    is not a decision, provider policy proof or signing authorization.
    """
    from app.infrastructure_automation.remote_combined_dns_policy import prepare_combined_dns_policy_review
    from app.infrastructure_automation.remote_technical_context import (
        TechnicalDnsRequirement,
        validated_technical_dns_rows,
    )

    try:
        value = parse_input_offer(raw, now=now)
        if (
            type(provider_policy_reference) is not str
            or provider_policy_reference != provider_policy_reference.strip()
            or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._:/@-]{0,127}', provider_policy_reference) is None
            or type(rows) is not list
            or not 1 <= len(rows) <= 24
            or any(type(row) is not dict or set(row) != {'asset_id', 'name', 'expected_ipv4'} for row in rows)
            or base_context.connection_id != value['scope']['connection_id']
            or base_context.dns_policy_ref is not None
            or base_context.dns_requirements != ()
            or targets != _targets(value['targets'])
            or base_context.fingerprint(targets) != value['base_context_fingerprint']
            or _utc(value['expires_at']) > scope_expires_at
        ):
            raise _deny()
        offer_fp = sha256(raw).hexdigest()
        requirements = tuple(TechnicalDnsRequirement(**row) for row in rows)
        ordered = validated_technical_dns_rows(offer_fp, requirements, set(base_context.inventory()))
        policy_ref = sha256(
            canonical(
                dict(
                    schema='kaori.automation.explicit_provider_dns_policy_declaration.v1',
                    offer_fingerprint=offer_fp,
                    provider_policy_reference=provider_policy_reference,
                    requirements=ordered,
                    source_owner_id=value['source_owner_id'],
                )
            )
        ).hexdigest()
        review = prepare_combined_dns_policy_review(
            read_context=lambda: (base_context, targets, scope_expires_at),
            read_provider_policy=lambda: (policy_ref, tuple(TechnicalDnsRequirement(**row) for row in ordered)),
            issued_at=_utc(value['issued_at']),
            expires_at=_utc(value['expires_at']),
            clock=lambda: now,
        )
        wire = canonical(
            dict(
                schema='kaori.automation.native_dns_policy_declaration.v1',
                offer_fingerprint=offer_fp,
                provider_policy_ref=policy_ref,
                provider_policy_reference=provider_policy_reference,
                review_fingerprint=review.fingerprint,
                review_statement=review.statement.hex(),
                requirements=ordered,
                **{flag: False for flag in FLAGS},
            )
        )
        return NativeDnsPolicyDeclaration(
            offer_fp, policy_ref, provider_policy_reference, review, wire, sha256(wire).hexdigest()
        )
    except Exception:
        raise _deny() from None
