"""Independent possession producer, never imported or exposed by a web route.

The separately isolated producer owns one native purpose Proxy. Its only sign
operation is for the current persisted exact issuer challenge after independent
receipt, scope and key readback. No root, token creation, key export/rotation,
material read, approval or generic caller-chosen data.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import UUID

import requests
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    decode_transit_signature,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import native_registration as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.native_issuer_inspection import _token
from app.secrets_pki.credential_issuer_resolution import verify_issuer_possession
from app.secrets_pki.issuer_authority import DeploymentAuthority
from scripts.devcontainer.issuer_custody import _expected

_ORIGIN = 'http://127.0.0.1:8104'
_KEY = 'kaori-x300-issuer/keys/kubespray-issuer'
_SIGN = 'kaori-x300-issuer/sign/kubespray-issuer'


def _deny() -> SecretProviderError:
    return SecretProviderError('Managed issuer possession not qualified; preserve target. No automatic retry.')


def _request(session: requests.Session, path: str, *, payload: dict | None = None) -> dict[str, Any]:
    if (payload is None and path not in ('sys/health', 'auth/token/lookup-self', _KEY)) or (
        payload is not None and path != _SIGN
    ):
        raise _deny()
    try:
        with session.request(
            'POST' if payload is not None else 'GET',
            _ORIGIN + '/v1/' + path,
            headers={'Accept': 'application/json', 'X-Vault-Request': 'true'},
            json=payload,
            timeout=5,
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                raise _deny()
            body = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                body.extend(chunk)
                if len(body) > 262144:
                    raise _deny()
            value = json.loads(body)
    except (requests.RequestException, ValueError):
        raise _deny() from None
    if not isinstance(value, dict):
        raise _deny()
    return value


def sign_current_issuer_possession(
    bundle: dict,
    *,
    read_pending: Callable[[], dict | None],
    read_authority: Callable[[], DeploymentAuthority | None],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Resolve the current protected reader again before and after one native sign."""
    if os.getenv('APP_ENV') != 'development':
        raise _deny()
    canonical = canonical_statement(bundle)
    if not 0 < len(canonical) <= 16384:
        raise _deny()
    value = json.loads(canonical)
    expected = _expected(value)
    authority = read_authority()
    if not isinstance(authority, DeploymentAuthority):
        raise _deny()
    target = expected.target
    scope = CredentialIssuerScope(
        target.integration_instance_id,
        target.provider_key,
        target.provider_namespace,
        target.mount,
        target.deployment_ref,
    )
    binding = authority.transit
    if (
        scope != authority.scope
        or scope.mount != 'kaori-automation'
        or authority.transit.key_sha256 != expected.key_sha256
        or sha256(bytes.fromhex(value['public_key_hex'])).hexdigest() != expected.key_sha256
        or (
            binding.provider_key,
            binding.endpoint,
            binding.namespace,
            binding.transit_mount,
            binding.key_name,
            binding.key_version,
        )
        != ('openbao', 'https://secret-store:8200', '', 'kaori-x300-issuer', 'kubespray-issuer', 1)
        or value['key_version'] != binding.key_version
        or authority.evidence_ref != value['deployment_evidence_ref']
        or authority.source_owner_id != expected.source_owner_id
        or authority.checker_id != value['checker_id']
        or expected.expires_at - expected.issued_at > timedelta(minutes=10)
    ):
        raise _deny()
    try:
        if str(UUID(binding.cluster_id)) != binding.cluster_id:
            raise _deny()
    except (AttributeError, ValueError):
        raise _deny() from None

    def current() -> datetime:
        latest = read_pending()
        checked = now()
        if (
            latest is None
            or canonical_statement(latest) != canonical
            or read_authority() != authority
            or not authority.issued_at <= checked < authority.expires_at
            or not expected.issued_at <= checked < expected.expires_at
        ):
            raise _deny()
        return checked

    current()
    with requests.Session() as session:
        session.trust_env = False

        def readback() -> bytes:
            native._require_health(_request(session, 'sys/health'), binding.cluster_id)
            _token(_request(session, 'auth/token/lookup-self').get('data'), 'possession')
            key = qualify_transit_public_key(_request(session, _KEY).get('data'), binding)
            if key is None or key.hex() != value['public_key_hex']:
                raise _deny()
            return key

        key = readback()
        current()
        result = _request(
            session,
            _SIGN,
            payload={
                'input': base64.b64encode(canonical_statement(value['possession'])).decode('ascii'),
                'key_version': binding.key_version,
            },
        )
        data = result.get('data')
        signature = data.get('signature') if isinstance(data, dict) else None
        decoded = decode_transit_signature(signature, key_version=binding.key_version)
        if decoded is None or not verify_issuer_possession(
            expected, signature=decoded, verification_key=Ed25519PublicKey.from_public_bytes(key), now=current()
        ):
            raise _deny()
        if readback() != key:
            raise _deny()
        current()
        return signature
