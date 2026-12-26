"""Installer enrollment for a stable, connection-scoped OpenBao writer."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.infrastructure_automation.kubernetes.inventory_kv import (
    InventoryStoreReference,
)
from app.infrastructure_automation.kubernetes.inventory_publication_review import inventory_publisher_policy_name

PUBLISHER_MAX_TTL_SECONDS = 300


def render_enrolled_publisher_policy(reference: InventoryStoreReference) -> str:
    """Allow create/read on one segment beneath this connection, never update/delete."""
    name = inventory_publisher_policy_name(reference)
    path = reference.path.removeprefix('/v1/').removesuffix(reference.fingerprint) + '+'
    return (
        'path "auth/token/lookup-self" { capabilities = ["read"] }\n'
        f'path "{path}" {{ capabilities = ["create", "read"] }}'
        f'\npath "sys/policies/acl/{name}" {{ capabilities = ["read"] }}'
        '\npath "auth/token/revoke-self" { capabilities = ["update"] }'
    )


def plan_inventory_publisher_enrollment(reference: InventoryStoreReference, public_pem: str) -> dict[str, Any]:
    """Produce a public-only candidate; never mount auth, install ACL, or log in."""
    if (
        not isinstance(reference, InventoryStoreReference)
        or reference.mount != 'kaori-automation'
        or type(reference.connection_id) is not int
        or not 1 <= reference.connection_id <= 2_147_483_647
        or not isinstance(reference.cluster_id, str)
        or not isinstance(public_pem, str)
        or not public_pem.isascii()
        or not 1 <= len(public_pem) <= 1024
    ):
        raise ValueError('An exact local inventory and public publisher key are required.')
    try:
        cluster = str(UUID(reference.cluster_id))
        key = serialization.load_pem_public_key(public_pem.encode('ascii'))
        if cluster != reference.cluster_id or not isinstance(key, rsa.RSAPublicKey) or key.key_size != 3072:
            raise ValueError()
        pem = key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode(
            'ascii'
        )
        if pem != public_pem:
            raise ValueError()
        policy_name = inventory_publisher_policy_name(reference)
        policy = render_enrolled_publisher_policy(reference)
    except (TypeError, ValueError):
        raise ValueError('An exact local inventory and public publisher key are required.') from None
    authority = f'inventory-{reference.connection_id}'
    issuer = f'urn:kaori:operator:{cluster}:{authority}'
    audience = f'urn:kaori:openbao:{cluster}:{authority}'
    return {
        'schema': 'kaori.inventory.publisher.enrollment.v2',
        'provider_id': reference.provider_id,
        'cluster_id': cluster,
        'connection_id': reference.connection_id,
        'inventory_fingerprint': reference.fingerprint,
        'auth_mount': f'kaori-inv-{reference.connection_id}-jwt',
        'auth_type': 'jwt',
        'role': 'publisher',
        'policy_name': policy_name,
        'policy': policy,
        'auth_config': {
            'jwt_validation_pubkeys': [pem],
            'jwt_supported_algs': ['RS256'],
            'bound_issuer': issuer,
        },
        'role_config': {
            'role_type': 'jwt',
            'user_claim': 'sub',
            'bound_subject': issuer,
            'bound_audiences': [audience],
            'bound_claims': {
                'kaori_cluster': cluster,
                'kaori_authority': authority,
                'kaori_connection': str(reference.connection_id),
            },
            'bound_claims_type': 'string',
            'expiration_leeway': -1,
            'not_before_leeway': -1,
            'clock_skew_leeway': -1,
            'token_policies': [policy_name],
            'token_no_default_policy': True,
            'token_type': 'service',
            'token_ttl': PUBLISHER_MAX_TTL_SECONDS,
            'token_max_ttl': PUBLISHER_MAX_TTL_SECONDS,
            'token_explicit_max_ttl': PUBLISHER_MAX_TTL_SECONDS,
            'token_period': 0,
        },
        'publication_authorized': False,
        'execution_authorized': False,
    }
