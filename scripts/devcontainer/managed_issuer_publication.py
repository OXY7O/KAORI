"""Protected host coordination of one committed issuer proof publication.

No web route or generic signer API. Internal adapters separately own the current
committed reader, native Transit possession purpose, independently controlled
custody signer, and networkless append-only publisher. No automatic approval.
A changed, expired, conflicted or unknown result stops without retry.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import decode_transit_signature
from app.secrets_pki.credential_issuer_resolution import verify_issuer_possession
from app.secrets_pki.issuer_authority import DeploymentAuthority, _utc_time
from scripts.devcontainer.issuer_custody import _expected


def _deny() -> ValueError:
    return ValueError('Current issuer evidence is unqualified; preserve target. No automatic retry.')


def publish_current_issuer_evidence(
    *,
    read_pending: Callable[[], dict | None],
    read_authority: Callable[[], DeploymentAuthority | None],
    read_published: Callable[[dict, datetime], str | None],
    native_sign: Callable[[dict], str],
    qualify_custody: Callable[[dict, str, datetime], dict],
    independent_sign: Callable[[dict], bytes],
    publish: Callable[[dict, str, dict, bytes, datetime], str],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Orchestrate existing exact authority adapters; no caller-selected key/target."""
    first = read_pending()
    if first is None:
        raise _deny()
    canonical = canonical_statement(first)
    if not 0 < len(canonical) <= 16384:
        raise _deny()
    bundle = json.loads(canonical)
    expected = _expected(bundle)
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
    verification_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(bundle['public_key_hex']))
    if (
        authority.scope != scope
        or authority.transit.provider_key != 'openbao'
        or authority.transit.key_sha256 != expected.key_sha256
        or sha256(verification_key.public_bytes_raw()).hexdigest() != expected.key_sha256
        or authority.transit.key_version != bundle['key_version']
        or authority.source_owner_id != expected.source_owner_id
        or authority.checker_id != bundle['checker_id']
        or authority.evidence_ref != bundle['deployment_evidence_ref']
        or expected.expires_at - expected.issued_at > timedelta(minutes=10)
    ):
        raise _deny()

    def current() -> datetime:
        checked = now()
        latest = read_pending()
        if (
            latest is None
            or canonical_statement(latest) != canonical
            or read_authority() != authority
            or not authority.issued_at <= checked < authority.expires_at
            or not expected.issued_at <= checked < expected.expires_at
        ):
            raise _deny()
        return checked

    checked = current()
    already = read_published(bundle, checked)
    if already is not None:
        if not isinstance(already, str) or re.fullmatch(r'[a-f0-9]{64}', already) is None:
            raise _deny()
        current()
        return already
    current()
    signature = native_sign(json.loads(canonical))
    checked = current()
    decoded = decode_transit_signature(signature, key_version=authority.transit.key_version)
    if decoded is None or not verify_issuer_possession(
        expected, signature=decoded, verification_key=verification_key, now=checked
    ):
        raise _deny()
    payload = qualify_custody(json.loads(canonical), signature, checked)
    issued = _utc_time(payload.get('issued_at')) if isinstance(payload, dict) else None
    expires = _utc_time(payload.get('expires_at')) if isinstance(payload, dict) else None
    if (
        issued is None
        or expires is None
        or not expected.issued_at <= issued <= checked < expires <= min(expected.expires_at, authority.expires_at)
        or payload.get('schema') != 'kaori.secrets.issuer_custody.v1'
        or payload.get('challenge_sha256') != expected.challenge_sha256
        or payload.get('deployment_evidence_ref') != authority.evidence_ref
        or payload.get('revision_number') != target.revision_number
        or payload.get('source_owner_id') != authority.source_owner_id
        or payload.get('checker_id') != authority.checker_id
        or payload.get('key_sha256') != expected.key_sha256
        or payload.get('state') != 'active'
    ):
        raise _deny()
    qualified = canonical_statement(payload)
    current()
    if read_published(bundle, now()) is not None:
        raise _deny()
    signed = independent_sign(json.loads(qualified))
    checked = current()
    if not isinstance(signed, bytes) or not 0 < len(signed) <= 16384:
        raise _deny()
    envelope = json.loads(signed)
    if (
        not isinstance(envelope, dict)
        or set(envelope) != {'payload', 'signature'}
        or canonical_statement(envelope) != signed
        or canonical_statement(envelope['payload']) != qualified
    ):
        raise _deny()
    digest = publish(json.loads(canonical), signature, json.loads(qualified), signed, checked)
    if digest != sha256(signed).hexdigest() or read_published(bundle, now()) != digest:
        raise _deny()
    return digest
