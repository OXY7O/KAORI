"""Prepare deployment receipt bytes for an independent OpenBao operator.

This tool holds no signing key, never calls OpenBao, and never installs or
admits a receipt. Its output is not runtime authority.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import canonical_statement, verify_statement
from app.secrets_pki.issuer_authority import _DEPLOYMENT_SCHEMA, _deployment_fields, _utc_time

_LIMIT = 16384


def _bounded(path: Path, size: int) -> bytes:
    if not path.is_file():
        raise ValueError('Not a regular input.')
    with path.open('rb') as src:
        data = src.read(size + 1)
    if not 0 < len(data) <= size:
        raise ValueError('Input size is not qualified.')
    return data


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError('Duplicate JSON field.')
        result[name] = value
    return result


def _prepare(data: bytes, now: datetime) -> tuple[dict[str, object], datetime, datetime]:
    payload = json.loads(data, object_pairs_hook=_unique_object)
    if type(payload) is not dict or payload.get('schema') != _DEPLOYMENT_SCHEMA or payload.get('state') != 'active':
        raise ValueError('Not a deployment payload.')
    scope = payload.get('scope')
    if type(scope) is not dict:
        raise ValueError('Missing scope.')
    selector = CredentialIssuerScope(**scope)
    if selector.provider_key != 'openbao' or _deployment_fields(payload, selector) is None:
        raise ValueError('Invalid exact scope.')
    owner, checker = payload.get('source_owner_id'), payload.get('checker_id')
    if type(owner) is not int or type(checker) is not int or min(owner, checker) <= 0 or owner == checker:
        raise ValueError('Owner and checker must be distinct.')
    issued = _utc_time(payload.get('issued_at'))
    expires = _utc_time(payload.get('expires_at'))
    if issued is None or expires is None or not issued <= now < expires or expires - issued > timedelta(hours=24):
        raise ValueError('Receipt is not current or exceeds 24 hours.')
    return payload, issued, expires


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('payload', type=Path, help='Completed unsigned deployment payload JSON')
    parser.add_argument('--root-pin', type=Path, help='Independently approved root.pub (public hex only)')
    parser.add_argument('--signature', type=Path, help='Independent Ed25519 signature (hex only)')
    options = parser.parse_args()
    if (options.root_pin is None) != (options.signature is None):
        parser.error('--root-pin and --signature must be supplied together')
    try:
        now = datetime.now(UTC)
        payload, issued, expires = _prepare(_bounded(options.payload, _LIMIT), now)
        statement = canonical_statement(payload)
        if options.root_pin is None or options.signature is None:
            result = statement
        else:
            pin = _bounded(options.root_pin, 66).decode('ascii').strip()
            signature = _bounded(options.signature, 130).decode('ascii').strip()
            if re.fullmatch(r'[a-f0-9]{64}', pin) is None or re.fullmatch(r'[a-f0-9]{128}', signature) is None:
                raise ValueError('Pin or signature encoding is invalid.')
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pin))
            if sha256(key.public_bytes_raw()).hexdigest() == payload.get('key_sha256') or not verify_statement(
                statement,
                issued_at=issued,
                expires_at=expires,
                signature=bytes.fromhex(signature),
                verification_key=key,
                now=now,
            ):
                raise ValueError('Independent signature is invalid.')
            result = canonical_statement({'payload': payload, 'signature': signature})
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        print('Issuer receipt preparation denied; no output was written.', file=sys.stderr)
        return 1
    sys.stdout.buffer.write(result)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
