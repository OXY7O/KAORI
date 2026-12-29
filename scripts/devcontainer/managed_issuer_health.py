"""Installer-only readback of the exact managed issuer purpose roles.

No sign, token return, state mutation, host access or activation. The public
scope is bound to the existing independently signed deployment receipt.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime

import requests

from app.access.scope_policy import CredentialIssuerScope
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import qualify_transit_public_key
from app.integrations.secrets_management.secrets_pki.providers.openbao import native_registration as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.native_issuer_inspection import (
    _token,
    observe_managed_issuer,
)
from app.secrets_pki.issuer_authority import resolve_deployment_authority
from scripts.devcontainer.managed_issuer_possession import _KEY, _request
from scripts.devcontainer.managed_issuer_protocol import canonical_statement


def qualify_health(packet: dict) -> dict:
    if os.getenv('APP_ENV') != 'development' or set(packet) != {
        'role',
        'issuer_instance_id',
        'deployment_ref',
        'cluster_id',
        'key_sha256',
        'source_owner_id',
        'checker_id',
    }:
        raise ValueError('Unqualified managed issuer health request.')
    role = packet['role']
    if role not in ('readers', 'possession') or type(packet['issuer_instance_id']) is not int:
        raise ValueError('Unqualified managed issuer health request.')
    scope = CredentialIssuerScope(
        packet['issuer_instance_id'], 'openbao', '', 'kaori-automation', packet['deployment_ref']
    )
    authority = resolve_deployment_authority(scope, now=datetime.now(UTC))
    if authority is None or (
        authority.transit.cluster_id,
        authority.transit.key_sha256,
        authority.source_owner_id,
        authority.checker_id,
        authority.transit.key_version,
    ) != (packet['cluster_id'], packet['key_sha256'], packet['source_owner_id'], packet['checker_id'], 1):
        raise ValueError('Unqualified managed issuer deployment.')
    if role == 'readers':
        for purpose in ('owner', 'checker'):
            observe_managed_issuer(authority.transit, purpose=purpose)
    else:
        # The possession namespace may read its exact public key, but this
        # health probe must never call the native sign endpoint.
        with requests.Session() as session:
            session.trust_env = False
            native._require_health(_request(session, 'sys/health'), authority.transit.cluster_id)
            _token(_request(session, 'auth/token/lookup-self').get('data'), 'possession')
            if qualify_transit_public_key(_request(session, _KEY).get('data'), authority.transit) is None:
                raise ValueError('Unqualified managed issuer possession role.')
    return {'schema': 'kaori.issuer.health.v1', 'role': role, 'status': 'qualified'}


def main() -> int:
    try:
        raw = sys.stdin.buffer.read(8193)
        if not 0 < len(raw) <= 8192:
            raise ValueError('Invalid health packet.')
        packet = json.loads(raw)
        if not isinstance(packet, dict) or canonical_statement(packet) != raw:
            raise ValueError('Invalid health packet.')
        sys.stdout.buffer.write(canonical_statement(qualify_health(packet)))
        return 0
    except (ValueError, KeyError, TypeError, OSError, RuntimeError):
        print('MANAGED_ISSUER_HEALTH=REFUSED', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
