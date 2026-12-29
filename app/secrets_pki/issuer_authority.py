"""Independent deployment-owned issuer authority resolution (#5245).

Only the fixed operator-managed, read-only authority directory may supply
pins and current signed enrollment/custody receipts. Application callers
cannot choose a verification key, path, or assert that evidence is verified.
No private key, credential material, generic signing or provider write.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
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
    decode_transit_signature,
    valid_transit_binding,
)
from app.secrets_pki.credential_issuer_resolution import IssuerPossessionChallenge, verify_issuer_possession
from app.security.authority_files import list_authority_files, read_authority_file

_AUTHORITY_DIR = Path('/run/kaori/issuer-authority')
_DIGEST = re.compile(r'[a-f0-9]{64}')
_SIGNATURE = re.compile(r'[a-f0-9]{128}')
_MAX_BYTES = 16384
_MAX_RECEIPT_LIFETIME = timedelta(hours=24)
_MAX_OBSERVATION_AGE = timedelta(seconds=60)
_DEPLOYMENT_SCHEMA = 'kaori.secrets.issuer_deployment.v1'
_CUSTODY_SCHEMA = 'kaori.secrets.issuer_custody.v1'
_CREDENTIAL_SCHEMA = 'kaori.secrets.typed_credential_evidence.v1'
_MAX_CREDENTIAL_GENERATIONS = 64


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
    if (
        name != 'root.pub'
        and re.fullmatch(
            r'(?:(?:deployment|custody|possession)-[a-f0-9]{64}|credential-[a-f0-9]{64}(?:-[0-9]{4})?)\.json', name
        )
        is None
    ):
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


def possession_delivery_present(challenge_sha256: str) -> bool:
    """Presentation hint only; never claims the public proof is valid or authorizes approval."""
    return _digest(challenge_sha256) and all(
        _read_authority_file(f'{kind}-{challenge_sha256}.json') is not None for kind in ('custody', 'possession')
    )


def resolve_delivered_possession(
    expected: IssuerPossessionChallenge, *, checker_id: int, observation: TransitIssuerObservation, now: datetime
) -> str | None:
    """Read the public proof only alongside its independently signed current custody receipt.

    No signing, token transport, approval or challenge consumption takes place here.
    The caller still enforces the locked lifecycle writer and exact actor admission.
    """
    custody = resolve_custody_authority(expected, checker_id=checker_id, observation=observation, now=now)
    if custody is None:
        return None
    name = f'possession-{expected.challenge_sha256}.json'
    raw = _read_authority_file(name)
    if raw is None:
        return None
    try:
        value = json.loads(raw)
        if (
            not isinstance(value, dict)
            or set(value) != {'schema', 'challenge_sha256', 'custody_evidence_ref', 'signature'}
            or canonical_statement(value) != raw
            or value['schema'] != 'kaori.secrets.issuer_possession_delivery.v1'
            or value['challenge_sha256'] != expected.challenge_sha256
            or value['custody_evidence_ref'] != custody.evidence_ref
        ):
            return None
        signature = decode_transit_signature(value['signature'], key_version=custody.deployment.transit.key_version)
        if signature is None or not verify_issuer_possession(
            expected,
            signature=signature,
            verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(observation.public_key_hex)),
            now=now,
        ):
            return None
        if (
            _read_authority_file(name) != raw
            or resolve_custody_authority(expected, checker_id=checker_id, observation=observation, now=now) != custody
        ):
            return None
        return value['signature']
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return None


@dataclass(frozen=True, slots=True, repr=False)
class TypedCredentialEvidence:
    """Redacted proof correlation, not a material-use permit."""

    evidence_ref: str
    issued_at: datetime
    expires_at: datetime


def credential_evidence_name(selector: ProviderCredentialVersionSelector, generation: int = 0) -> str:
    """Stable legacy generation zero and bounded append-only subsequent filenames."""
    if type(generation) is not int or not 0 <= generation < _MAX_CREDENTIAL_GENERATIONS:
        raise ValueError('Credential evidence generation is not qualified.')
    digest = sha256(canonical_statement({'selector': asdict(selector)})).hexdigest()
    suffix = f'-{generation:04d}' if generation else ''
    return f'credential-{digest}{suffix}.json'


def _credential_names(selector: ProviderCredentialVersionSelector) -> tuple[str, ...] | None:
    return list_authority_files(
        _AUTHORITY_DIR,
        credential_evidence_name(selector).removesuffix('.json'),
        max_matches=_MAX_CREDENTIAL_GENERATIONS,
    )


def inspect_credential_evidence_history(
    selector: ProviderCredentialVersionSelector,
    *,
    deployment: DeploymentAuthority,
    issuer_evidence_ref: str,
    verification_key: Ed25519PublicKey,
    now: datetime,
    names: tuple[str, ...] | None,
    read: Callable[[str], bytes | None],
    pin: bytes,
) -> tuple[TypedCredentialEvidence, ...] | None:
    """Verify an entire contiguous same-authority history, including expired generations.

    Expired proof is checked at its signed issuance time solely for historical
    integrity, never for current authorization. Gaps, malformed receipts, overlaps
    and future issuance fail closed. A protected root remains the storage trust
    boundary (deleting an entire trailing suffix cannot be proven by these files).
    """
    if names is None or len(names) > _MAX_CREDENTIAL_GENERATIONS:
        return None
    expected = tuple(credential_evidence_name(selector, index) for index in range(len(names)))
    if len(set(names)) != len(names) or set(names) != set(expected):
        return None
    history = []
    for name in expected:
        raw = read(name)
        if raw is None:
            return None
        try:
            issued = _utc_time(json.loads(raw)['payload']['issued_at'])
        except (UnicodeError, ValueError, KeyError, TypeError, RecursionError):
            return None
        if issued is None or issued > now or (history and history[-1].expires_at > issued):
            return None
        result = inspect_signed_authority(raw, pin, schema=_CREDENTIAL_SCHEMA, now=issued)
        if result is None:
            return None
        evidence = _qualify_typed_receipt(
            selector,
            deployment=deployment,
            issuer_evidence_ref=issuer_evidence_ref,
            verification_key=verification_key,
            result=result,
            now=issued,
        )
        if evidence is None:
            return None
        history.append(evidence)
    return tuple(history)


def credential_evidence_history(
    selector: ProviderCredentialVersionSelector,
    *,
    deployment: DeploymentAuthority,
    issuer_evidence_ref: str,
    verification_key: Ed25519PublicKey,
    now: datetime,
) -> tuple[TypedCredentialEvidence, ...] | None:
    """Use only the fixed read-only authority directory, re-read pin and names."""
    pin = _read_authority_file('root.pub')
    names = _credential_names(selector)
    if pin is None or names is None:
        return None
    history = inspect_credential_evidence_history(
        selector,
        deployment=deployment,
        issuer_evidence_ref=issuer_evidence_ref,
        verification_key=verification_key,
        now=now,
        names=names,
        read=_read_authority_file,
        pin=pin,
    )
    if _read_authority_file('root.pub') != pin or _credential_names(selector) != names:
        return None
    return history


def credential_publication_name(
    selector: ProviderCredentialVersionSelector,
    history: tuple[TypedCredentialEvidence, ...],
    *,
    issued_at: datetime,
    evidence_ref: str,
) -> str | None:
    """Only append after the previous original expiry, or retry exact latest bytes."""
    if history and history[-1].evidence_ref == evidence_ref and history[-1].issued_at == issued_at:
        return credential_evidence_name(selector, len(history) - 1)
    if len(history) >= _MAX_CREDENTIAL_GENERATIONS or (history and history[-1].expires_at > issued_at):
        return None
    return credential_evidence_name(selector, len(history))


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
    history = credential_evidence_history(
        selector,
        deployment=deployment,
        issuer_evidence_ref=issuer_evidence_ref,
        verification_key=verification_key,
        now=now,
    )
    if not history:
        return None
    latest = history[-1]
    return latest if latest.issued_at <= now < latest.expires_at else None


def _qualify_typed_receipt(
    selector: ProviderCredentialVersionSelector,
    *,
    deployment: DeploymentAuthority,
    issuer_evidence_ref: str,
    verification_key: Ed25519PublicKey,
    result: tuple[dict[str, object], datetime, datetime, str],
    now: datetime,
) -> TypedCredentialEvidence | None:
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
