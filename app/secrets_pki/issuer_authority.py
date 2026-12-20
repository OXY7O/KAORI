"""Independent deployment-owned issuer authority resolution (#5245).

Only the fixed operator-managed, read-only authority directory may supply
pins and current signed enrollment/custody receipts. Application callers
cannot choose a verification key, path, or assert that evidence is verified.
No private key, credential material, generic signing or provider write.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import (
    ProviderCredentialVersionSelector,
    canonical_statement,
    provider_credential_version_statement,
    verify_provider_credential_version_statement,
    verify_statement,
)
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    TransitIssuerObservation,
    valid_transit_binding,
)
from app.secrets_pki.credential_issuer_resolution import IssuerPossessionChallenge
from app.security.authority_files import read_authority_file

_AUTHORITY_DIR = Path('/run/kaori/issuer-authority')
_DIGEST = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')
_MAX_BYTES = 16384
_MAX_RECEIPT_LIFETIME = timedelta(hours=24)
_MAX_OBSERVATION_AGE = timedelta(seconds=60)
_DEPLOYMENT_SCHEMA = 'kaori.secrets.issuer_deployment.v1'
_CUSTODY_SCHEMA = 'kaori.secrets.issuer_custody.v1'


@dataclass(frozen=True, slots=True, repr=False)
class DeploymentAuthority:
    scope: CredentialIssuerScope
    transit: TransitIssuerBinding
    source_owner_id: int
    checker_id: int
    issued_at: datetime
    expires_at: datetime
    evidence_ref: str


@dataclass(frozen=True, slots=True, repr=False)
class CustodyAuthority:
    deployment: DeploymentAuthority
    revision_number: int
    challenge_sha256: str
    issued_at: datetime
    expires_at: datetime
    evidence_ref: str


def _digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _actor(value: object) -> bool:
    return type(value) is int and value > 0


def _read_authority_file(name: str) -> bytes | None:
    """Fixed issuer artifact names only; shared hardened read-only file reader."""
    if name != 'root.pub' and re.fullmatch(r'(deployment|custody|credential)-[a-f0-9]{64}\.json', name) is None:
        return None
    return read_authority_file(_AUTHORITY_DIR, name, max_bytes=_MAX_BYTES)


def _utc_time(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.utcoffset() == timedelta(0) and parsed.isoformat() == value else None


def _signed_payload(name: str, schema: str, now: datetime) -> tuple[dict[str, object], datetime, datetime, str] | None:
    """Re-read independent pin and current receipt for every decision; no caching."""
    pin = _read_authority_file('root.pub')
    raw = _read_authority_file(name)
    if pin is None or raw is None:
        return None
    return inspect_signed_authority(raw, pin, schema=schema, now=now)


def inspect_signed_authority(
    raw: bytes, pin: bytes, *, schema: str, now: datetime
) -> tuple[dict[str, object], datetime, datetime, str] | None:
    """Verify public bytes. This never establishes filesystem or runtime authority."""
    if not isinstance(now, datetime) or now.utcoffset() is None or not 0 < len(raw) <= _MAX_BYTES:
        return None
    try:
        pin_text = pin.decode('ascii').strip()
        envelope = json.loads(raw)
        if not _digest(pin_text) or not isinstance(envelope, dict) or set(envelope) != {'payload', 'signature'}:
            return None
        # Canonical wire encoding denies duplicate fields and alternate JSON representations.
        if canonical_statement(envelope) != raw.strip():
            return None
        payload, signature = envelope['payload'], envelope['signature']
        if not isinstance(payload, dict) or not isinstance(signature, str) or not _SIGNATURE.fullmatch(signature):
            return None
        if payload.get('schema') != schema or payload.get('state') != 'active':
            return None
        issued, expires = _utc_time(payload.get('issued_at')), _utc_time(payload.get('expires_at'))
        if issued is None or expires is None or not timedelta(0) < expires - issued <= _MAX_RECEIPT_LIFETIME:
            return None
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pin_text))
        if not verify_statement(
            canonical_statement(payload),
            issued_at=issued,
            expires_at=expires,
            signature=bytes.fromhex(signature),
            verification_key=key,
            now=now,
        ):
            return None
        # The independent recovery authority must not be the candidate issuer.
        if payload.get('key_sha256') == sha256(key.public_bytes_raw()).hexdigest():
            return None
        return payload, issued, expires, sha256(raw.strip()).hexdigest()
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return None


def deployment_identity_ref(scope: CredentialIssuerScope, transit: TransitIssuerBinding) -> str:
    """Canonical deployment identity excludes rotating issuer key material."""
    return scoped_deployment_reference(scope, endpoint=transit.endpoint, cluster_id=transit.cluster_id)


def scoped_deployment_reference(scope: CredentialIssuerScope, *, endpoint: str, cluster_id: str) -> str:
    """Compute only the metadata selector, without inventing Transit identity or authority."""
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.secrets.deployment_identity.v1',
                'instance_id': scope.instance_id,
                'provider_key': scope.provider_key,
                'provider_namespace': scope.provider_namespace,
                'mount': scope.mount,
                'endpoint': endpoint,
                'cluster_id': cluster_id,
            }
        )
    ).hexdigest()


def _deployment_fields(payload: dict[str, object], scope: CredentialIssuerScope) -> TransitIssuerBinding | None:
    if set(payload) != {
        'schema',
        'state',
        'scope',
        'transit',
        'key_sha256',
        'source_owner_id',
        'checker_id',
        'issued_at',
        'expires_at',
    }:
        return None
    if canonical_statement({'scope': payload['scope']}) != canonical_statement({'scope': asdict(scope)}):
        return None
    if not isinstance(payload['transit'], dict):
        return None
    fields = payload['transit']
    if set(fields) != {
        'provider_key',
        'endpoint',
        'cluster_id',
        'namespace',
        'transit_mount',
        'key_name',
        'key_version',
        'key_sha256',
    }:
        return None
    transit = TransitIssuerBinding(**fields)
    if (
        not valid_transit_binding(transit)
        or transit.provider_key != scope.provider_key
        or transit.namespace != scope.provider_namespace
        or payload['key_sha256'] != transit.key_sha256
        or deployment_identity_ref(scope, transit) != scope.deployment_ref
    ):
        return None
    return transit


def resolve_deployment_authority(scope: CredentialIssuerScope, *, now: datetime) -> DeploymentAuthority | None:
    """Independently pinned, current operator-signed exact deployment enrollment."""
    if (
        not isinstance(scope, CredentialIssuerScope)
        or not _digest(scope.deployment_ref)
        or type(scope.instance_id) is not int
        or scope.instance_id <= 0
        or scope.provider_key not in ('vault', 'openbao')
        or not isinstance(scope.provider_namespace, str)
        or not isinstance(scope.mount, str)
        or not scope.mount
        or any(ord(char) < 32 or ord(char) == 127 or char in '*+' for char in scope.provider_namespace + scope.mount)
    ):
        return None
    result = _signed_payload(f'deployment-{scope.deployment_ref}.json', _DEPLOYMENT_SCHEMA, now)
    if result is None:
        return None
    payload, issued, expires, evidence_ref = result
    transit = _deployment_fields(payload, scope)
    owner, checker = payload.get('source_owner_id'), payload.get('checker_id')
    if transit is None or type(owner) is not int or type(checker) is not int:
        return None
    if not _actor(owner) or not _actor(checker) or owner == checker:
        return None
    return DeploymentAuthority(scope, transit, owner, checker, issued, expires, evidence_ref)


def resolve_deployment_reference(deployment_ref: str, *, now: datetime) -> DeploymentAuthority | None:
    """Resolve an opaque selector through the existing independent signed authority."""
    if not _digest(deployment_ref):
        return None
    result = _signed_payload(f'deployment-{deployment_ref}.json', _DEPLOYMENT_SCHEMA, now)
    if result is None:
        return None
    fields = result[0].get('scope')
    if not isinstance(fields, dict) or fields.get('deployment_ref') != deployment_ref:
        return None
    try:
        scope = CredentialIssuerScope(**fields)
        return resolve_deployment_authority(scope, now=now)
    except (TypeError, ValueError, AttributeError):
        return None


def _challenge_window_current(expected: IssuerPossessionChallenge, now: datetime) -> bool:
    """Reject malformed or expired challenge context before resolving authority."""
    return not (
        not isinstance(expected, IssuerPossessionChallenge)
        or not _digest(expected.challenge_sha256)
        or not isinstance(now, datetime)
        or now.utcoffset() is None
        or not isinstance(expected.issued_at, datetime)
        or expected.issued_at.utcoffset() is None
        or not isinstance(expected.expires_at, datetime)
        or expected.expires_at.utcoffset() is None
        or not expected.issued_at <= now < expected.expires_at
    )


def resolve_custody_authority(
    expected: IssuerPossessionChallenge, *, checker_id: int, observation: TransitIssuerObservation, now: datetime
) -> CustodyAuthority | None:
    """Bind fresh independent receipt to expected committed challenge and native read.

    Internal caller must reconstruct expected from locked persisted intent,
    obtain the native observation itself before DB locks, and authenticate
    actors with canonical Access. No caller-supplied authority is sufficient.
    """
    if not _challenge_window_current(expected, now):
        return None
    target = expected.target
    scope = CredentialIssuerScope(
        target.integration_instance_id,
        target.provider_key,
        target.provider_namespace,
        target.mount,
        target.deployment_ref,
    )
    deployment = resolve_deployment_authority(scope, now=now)
    if (
        deployment is None
        or deployment.source_owner_id != expected.source_owner_id
        or deployment.checker_id != checker_id
        or deployment.transit.key_sha256 != expected.key_sha256
        or not isinstance(observation, TransitIssuerObservation)
        or observation.binding != deployment.transit
        or not _digest(observation.public_key_hex)
        or sha256(bytes.fromhex(observation.public_key_hex)).hexdigest() != expected.key_sha256
        or not isinstance(observation.observed_at, datetime)
        or observation.observed_at.utcoffset() is None
        or not timedelta(0) <= now - observation.observed_at <= _MAX_OBSERVATION_AGE
    ):
        return None
    result = _signed_payload(f'custody-{expected.challenge_sha256}.json', _CUSTODY_SCHEMA, now)
    if result is None:
        return None
    payload, issued, expires, evidence_ref = result
    if (
        set(payload)
        != {
            'schema',
            'state',
            'deployment_evidence_ref',
            'key_sha256',
            'revision_number',
            'challenge_sha256',
            'source_owner_id',
            'checker_id',
            'issued_at',
            'expires_at',
        }
        or payload['deployment_evidence_ref'] != deployment.evidence_ref
        or payload['key_sha256'] != expected.key_sha256
        or type(payload['revision_number']) is not int
        or payload['revision_number'] != target.revision_number
        or payload['challenge_sha256'] != expected.challenge_sha256
        or type(payload['source_owner_id']) is not int
        or payload['source_owner_id'] != expected.source_owner_id
        or type(payload['checker_id']) is not int
        or payload['checker_id'] != checker_id
        or not expected.issued_at <= issued <= now < expires <= min(expected.expires_at, deployment.expires_at)
    ):
        return None
    return CustodyAuthority(
        deployment, target.revision_number, expected.challenge_sha256, issued, expires, evidence_ref
    )


@dataclass(frozen=True, slots=True, repr=False)
class TypedCredentialEvidence:
    """Redacted proof correlation, not a material-use permit."""

    evidence_ref: str
    issued_at: datetime
    expires_at: datetime


def credential_evidence_name(selector: ProviderCredentialVersionSelector) -> str:
    """Fixed artifact name derived from canonical persisted selector only."""
    digest = sha256(canonical_statement({'selector': asdict(selector)})).hexdigest()
    return f'credential-{digest}.json'


def resolve_typed_credential_evidence(
    selector: ProviderCredentialVersionSelector,
    *,
    deployment: DeploymentAuthority,
    issuer_evidence_ref: str,
    verification_key: Ed25519PublicKey,
    now: datetime,
) -> TypedCredentialEvidence | None:
    """Independently attested exact-version schema plus provider issuer signature.

    The operator-managed root attests the provider-owner schema inspection and
    current custody. The issuer signs the existing exact-version statement.
    This cannot by itself establish live provider health or credential use.
    """
    if (
        not isinstance(selector, ProviderCredentialVersionSelector)
        or not isinstance(verification_key, Ed25519PublicKey)
        or not _digest(issuer_evidence_ref)
        or not isinstance(deployment, DeploymentAuthority)
        or not isinstance(now, datetime)
        or now.utcoffset() is None
    ):
        return None
    scope = deployment.scope
    credential = selector.credential
    if (
        not deployment.issued_at <= now < deployment.expires_at
        or (
            selector.provider_key,
            selector.deployment_ref,
            credential.integration_instance_id,
            credential.provider_namespace,
            credential.mount,
        )
        != (scope.provider_key, scope.deployment_ref, scope.instance_id, scope.provider_namespace, scope.mount)
        or sha256(verification_key.public_bytes_raw()).hexdigest() != deployment.transit.key_sha256
        or resolve_deployment_authority(scope, now=now) != deployment
    ):
        return None
    result = _signed_payload(credential_evidence_name(selector), 'kaori.secrets.typed_credential_evidence.v1', now)
    if result is None:
        return None
    payload, issued, expires, evidence_ref = result
    statement = provider_credential_version_statement(selector, issued_at=issued, expires_at=expires)
    signature = payload.get('issuer_signature')
    if (
        statement is None
        or set(payload)
        != {
            'schema',
            'state',
            'deployment_evidence_ref',
            'issuer_evidence_ref',
            'key_sha256',
            'statement_sha256',
            'issuer_signature',
            'source_owner_id',
            'checker_id',
            'issued_at',
            'expires_at',
        }
        or payload['deployment_evidence_ref'] != deployment.evidence_ref
        or payload['issuer_evidence_ref'] != issuer_evidence_ref
        or payload['key_sha256'] != deployment.transit.key_sha256
        or payload['statement_sha256'] != sha256(statement).hexdigest()
        or not isinstance(signature, str)
        or _SIGNATURE.fullmatch(signature) is None
        or type(payload['source_owner_id']) is not int
        or payload['source_owner_id'] != deployment.source_owner_id
        or type(payload['checker_id']) is not int
        or payload['checker_id'] != deployment.checker_id
        or not deployment.issued_at <= issued <= now < expires <= deployment.expires_at
        or not verify_provider_credential_version_statement(
            selector,
            issued_at=issued,
            expires_at=expires,
            signature=bytes.fromhex(signature),
            verification_key=verification_key,
            now=now,
        )
    ):
        return None
    return TypedCredentialEvidence(evidence_ref, issued, expires)
