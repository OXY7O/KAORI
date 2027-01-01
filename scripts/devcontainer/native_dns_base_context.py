"""Fixed redacted DNS base context read across the protected workspace pipe.

The App rederives the canonical current v4 source-only context; the portable
operator can validate the bounded packet without importing the App or crypto.
Typed consumers independently recompute its fingerprint; no policy or authority
is issued by this packet, and no resolver answer supplies expected values.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from ipaddress import IPv4Address, IPv4Network

from scripts.devcontainer.combined_native_review_offer import qualify_deployment_context
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _hex, _scope, _utc

SCHEMA = 'kaori.automation.native_dns_base_context.v1'
FLAGS = ('execution_authorized', 'mutation_authorized', 'full_preflight_verified')
_CONTEXT = {
    'connection_id',
    'target_authority_ref',
    'host_registry_fingerprint',
    'host_access_fingerprint',
    'inventory_store_binding',
    'members',
    'pod_cidr',
    'service_cidr',
    'dns_policy_ref',
    'dns_requirements',
}
_FIELDS = {'schema', 'scope', 'deployment', 'context', 'targets', 'fingerprint', 'expires_at', *FLAGS}


def _deny():
    return ValueError('Protected DNS base context unavailable or changed')


def qualify_base_context(value, *, scope, deployment, now):
    from scripts.devcontainer.native_dns_policy_input_offer import qualify_target_rows

    try:
        _scope(scope)
        expected_deployment = qualify_deployment_context(deployment, scope=scope, now=now)
        if (
            type(value) is not dict
            or set(value) != _FIELDS
            or value['schema'] != SCHEMA
            or value['scope'] != scope
            or value['deployment'] != expected_deployment
            or any(value[k] is not False for k in FLAGS)
            or not _hex(value['fingerprint'])
            or not now < _utc(value['expires_at']) <= _utc(expected_deployment['expires_at'])
        ):
            raise _deny()
        ctx = value['context']
        targets = qualify_target_rows(value['targets'])
        if (
            type(ctx) is not dict
            or set(ctx) != _CONTEXT
            or type(ctx['connection_id']) is not int
            or ctx['connection_id'] != scope['connection_id']
            or not all(
                _hex(ctx[k])
                for k in (
                    'target_authority_ref',
                    'host_registry_fingerprint',
                    'host_access_fingerprint',
                    'inventory_store_binding',
                )
            )
            or ctx['dns_policy_ref'] is not None
            or ctx['dns_requirements'] != []
            or type(ctx['members']) is not list
            or len(ctx['members']) != 3
            or any(
                type(row) is not dict or set(row) != {'asset_id', 'role', 'address', 'ssh_port'}
                for row in ctx['members']
            )
            or {row['asset_id']: row['role'] for row in ctx['members']} != {t['asset_id']: t['role'] for t in targets}
        ):
            raise _deny()
        addresses = []
        for member in ctx['members']:
            if (
                type(member['address']) is not str
                or str(IPv4Address(member['address'])) != member['address']
                or type(member['ssh_port']) is not int
                or not 1 <= member['ssh_port'] <= 65535
            ):
                raise _deny()
            addresses.append(IPv4Address(member['address']))
        pod, service = (IPv4Network(ctx[k]) for k in ('pod_cidr', 'service_cidr'))
        if (
            len(set(addresses)) != 3
            or pod.overlaps(service)
            or any(str(net) != ctx[key] for net, key in ((pod, 'pod_cidr'), (service, 'service_cidr')))
            or any(addr in pod or addr in service for addr in addresses)
            or len(canonical(value)) > 8192
        ):
            raise _deny()
        return json.loads(canonical(value))
    except Exception:
        raise _deny() from None


def typed_base_context(value):
    """Available only to actual App/workspace consumers with canonical policy code."""
    from app.infrastructure_automation.remote_technical_context import TechnicalInventoryMember, TechnicalReviewContext
    from scripts.devcontainer.native_dns_policy_input_offer import _targets

    try:
        raw = dict(value['context'])
        raw['members'] = tuple(TechnicalInventoryMember(**r) for r in raw['members'])
        raw['dns_requirements'] = ()
        context = TechnicalReviewContext(**raw)
        targets = _targets(value['targets'])
        if context.fingerprint(targets) != value['fingerprint']:
            raise _deny()
        return context, targets, _utc(value['expires_at'])
    except Exception:
        raise _deny() from None


def build_base_context(*, scope, deployment, context, targets, expires_at, now):
    if context.dns_policy_ref is not None or context.dns_requirements != ():
        raise _deny()
    data = dict(
        schema=SCHEMA,
        scope=scope,
        deployment=deployment,
        context=asdict(context),
        targets=[asdict(t) for t in targets],
        fingerprint=context.fingerprint(targets),
        expires_at=min(expires_at, _utc(deployment['expires_at'])).isoformat(),
        **{flag: False for flag in FLAGS},
    )
    value = qualify_base_context(json.loads(canonical(data)), scope=scope, deployment=deployment, now=now)
    typed_base_context(value)
    return value


def freeze_base_context(value, *, until, now):
    """Fixed offer deadline; a moving current scope expiry must only cover it."""
    if not now < until <= _utc(value['expires_at']):
        raise _deny()
    return {**value, 'expires_at': until.isoformat()}
