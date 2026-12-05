"""Read-only candidate registration observation through the private native Proxy.

The installer owns the network namespace, certificate delivery and policy
enrollment. Observation alone does not authorize registration or root retirement.
"""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import ExtendedKeyUsageOID

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError

PROXY_ORIGIN = 'http://127.0.0.1:8100'
REGISTRATION_POLICY = 'kaori-registration-native'
REGISTRATION_AUTH_MOUNT = 'kaori-registration-cert'
REGISTRATION_ROLE = 'registration'
TOKEN_TTL = 300
TOKEN_MAX_TTL = 900
_MAX_BODY = 262_144
_HEALTH = '/v1/sys/health'
_LOOKUP = '/v1/auth/token/lookup-self'
PUBLIC_LEAF = '/run/kaori/registration-public/client.crt'


def _deny() -> SecretProviderError:
    return SecretProviderError('Native registration Proxy observation was not qualified.')


def _read(session: requests.Session, path: str) -> dict[str, Any]:
    if path not in (_HEALTH, _LOOKUP):
        raise _deny()
    try:
        with session.get(
            PROXY_ORIGIN + path,
            headers={'Accept': 'application/json', 'X-Vault-Request': 'true'},
            timeout=5,
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                raise _deny()
            content = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                content.extend(chunk)
                if len(content) > _MAX_BODY:
                    raise _deny()
            result = json.loads(content)
    except (requests.RequestException, ValueError):
        raise _deny() from None
    if not isinstance(result, dict):
        raise _deny()
    return result


def _require_health(data: dict[str, Any], cluster_id: str) -> None:
    if (
        data.get('initialized') is not True
        or data.get('sealed') is not False
        or data.get('standby') is not False
        or data.get('performance_standby', False) is not False
        or data.get('version') != '2.7.3'
        or data.get('cluster_id') != cluster_id
    ):
        raise _deny()


def _require_token(data: object) -> None:
    if not isinstance(data, dict) or (
        data.get('policies') != [REGISTRATION_POLICY]
        or data.get('identity_policies') not in (None, [])
        or data.get('path') != f'auth/{REGISTRATION_AUTH_MOUNT}/login'
        or data.get('type') != 'service'
        or data.get('renewable') is not True
        or type(data.get('creation_ttl')) is not int
        or data.get('creation_ttl') != TOKEN_TTL
        or type(data.get('explicit_max_ttl')) is not int
        or data.get('explicit_max_ttl') != TOKEN_MAX_TTL
        or type(data.get('ttl')) is not int
        or not 0 < data['ttl'] <= TOKEN_MAX_TTL
    ):
        raise _deny()


def verify_native_registration_proxy(cluster_id: str) -> None:
    """Observe an exact cluster and bounded native identity; return no credential."""
    try:
        if str(UUID(cluster_id)) != cluster_id:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise _deny() from None
    with requests.Session() as session:
        # Never use ambient proxies, netrc or application auth.
        session.trust_env = False
        _require_health(_read(session, _HEALTH), cluster_id)
        _require_token(_read(session, _LOOKUP).get('data'))
        _require_health(_read(session, _HEALTH), cluster_id)


def exact_registration_leaf(pem: str) -> x509.Certificate:
    """Require one current public client leaf, never a CA or private key."""
    try:
        content = pem.strip().encode('ascii')
        if not 0 < len(content) <= 16_384:
            raise ValueError()
        cert = x509.load_pem_x509_certificate(content)
        if cert.public_bytes(serialization.Encoding.PEM).strip() != content.replace(b'\r\n', b'\n'):
            raise ValueError()
        constraints = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
        usage = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if constraints.ca or list(usage) != [ExtendedKeyUsageOID.CLIENT_AUTH]:
            raise ValueError()
        now = datetime.now(UTC)
        if not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
            raise ValueError()
        return cert
    except (ValueError, UnicodeError, x509.ExtensionNotFound):
        raise _deny() from None


def registration_leaf() -> str:
    return read_public_leaf(PUBLIC_LEAF)


def read_public_leaf(path: str) -> str:
    """Read the independently delivered public leaf, not the Proxy private key."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022 or not 0 < info.st_size <= 16_384:
                raise _deny()
            pem = stream.read(16_385).decode('ascii')
        return exact_registration_leaf(pem).public_bytes(serialization.Encoding.PEM).decode('ascii')
    except (OSError, ValueError):
        raise _deny() from None


def same_registration_leaf(actual: str, expected: str) -> bool:
    try:
        return exact_registration_leaf(actual).fingerprint(hashes.SHA256()) == exact_registration_leaf(
            expected
        ).fingerprint(hashes.SHA256())
    except SecretProviderError:
        return False
