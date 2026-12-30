"""Prepare exact OpenBao credential evidence without signing or publishing it.

Only an independently admitted provider-side workflow can inspect the native
schema, request the scoped Transit signature and obtain the independent
attestation. The private Transit adapter uses an ephemeral scoped token;
the offline assembly takes signatures, never private keys or SSH material.
It cannot activate an issuer, write authority files or grant access.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.common.credential_version_proof import (
    ProviderCredentialVersionSelector,
    canonical_statement,
    provider_credential_version_statement,
    verify_statement,
)
from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    _active_cluster,
    _transport,
    decode_transit_signature,
    qualify_transit_public_key,
    valid_transit_binding,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.ssh_credential_material import (
    qualify_exact_ssh_version,
    qualify_native_ssh_metadata,
)
from app.secrets_pki import issuer_authority
from app.secrets_pki.credential_issuer_resolution import (
    IssuerResolutionTarget,
    _latest_issuer,
    issuer_candidate_key,
)
from app.secrets_pki.native_credential_reader import NativeCredentialSelection, _paths, _qualify_token

_SCHEMA = 'kaori.secrets.typed_credential_evidence.v1'
_DIGEST = re.compile(r'[a-f0-9]{64}')


def prepare_credential_evidence_payload(
    selector: ProviderCredentialVersionSelector,
    *,
    deployment: issuer_authority.DeploymentAuthority,
    issuer_evidence_ref: str,
    verification_key: Ed25519PublicKey,
    issuer_signature: bytes,
    issued_at: datetime,
    expires_at: datetime,
    now: datetime,
) -> bytes | None:
    """Return only the canonical bytes for the independent attestation."""
    if (
        not isinstance(selector, ProviderCredentialVersionSelector)
        or not isinstance(deployment, issuer_authority.DeploymentAuthority)
        or not isinstance(issuer_evidence_ref, str)
        or _DIGEST.fullmatch(issuer_evidence_ref) is None
        or not isinstance(verification_key, Ed25519PublicKey)
        or not all(isinstance(t, datetime) and t.utcoffset() is not None for t in (issued_at, expires_at, now))
    ):
        return None
    statement = provider_credential_version_statement(selector, issued_at=issued_at, expires_at=expires_at)
    if statement is None:
        return None
    choice, scope = selector.credential, deployment.scope
    if (
        selector.provider_key != 'openbao'
        or selector.provider_key != scope.provider_key
        or selector.deployment_ref != scope.deployment_ref
        or (choice.integration_instance_id, choice.provider_namespace, choice.mount)
        != (scope.instance_id, scope.provider_namespace, scope.mount)
        or not deployment.issued_at <= issued_at <= now < expires_at <= deployment.expires_at
        or sha256(verification_key.public_bytes_raw()).hexdigest() != deployment.transit.key_sha256
        or issuer_authority.resolve_deployment_authority(scope, now=now) != deployment
        or not verify_statement(
            statement,
            issued_at=issued_at,
            expires_at=expires_at,
            signature=issuer_signature,
            verification_key=verification_key,
            now=now,
        )
    ):
        return None
    return canonical_statement(
        {
            'schema': _SCHEMA,
            'state': 'active',
            'deployment_evidence_ref': deployment.evidence_ref,
            'issuer_evidence_ref': issuer_evidence_ref,
            'key_sha256': deployment.transit.key_sha256,
            'statement_sha256': sha256(statement).hexdigest(),
            'issuer_signature': issuer_signature.hex(),
            'source_owner_id': deployment.source_owner_id,
            'checker_id': deployment.checker_id,
            'issued_at': issued_at.astimezone(UTC).isoformat(),
            'expires_at': expires_at.astimezone(UTC).isoformat(),
        }
    )


def assemble_credential_evidence(
    selector: ProviderCredentialVersionSelector,
    *,
    deployment: issuer_authority.DeploymentAuthority,
    issuer_evidence_ref: str,
    verification_key: Ed25519PublicKey,
    issuer_signature: bytes,
    independent_signature: bytes,
    issued_at: datetime,
    expires_at: datetime,
    now: datetime,
) -> tuple[str, bytes] | None:
    """Validate both signatures and return canonical public artifact, not a write."""
    if type(independent_signature) is not bytes or len(independent_signature) != 64:
        return None
    payload = prepare_credential_evidence_payload(
        selector,
        deployment=deployment,
        issuer_evidence_ref=issuer_evidence_ref,
        verification_key=verification_key,
        issuer_signature=issuer_signature,
        issued_at=issued_at,
        expires_at=expires_at,
        now=now,
    )
    if payload is None:
        return None
    pin = issuer_authority._read_authority_file('root.pub')
    if pin is None:
        return None
    raw = canonical_statement({'payload': json.loads(payload), 'signature': independent_signature.hex()})
    if issuer_authority.inspect_signed_authority(raw, pin, schema=_SCHEMA, now=now) is None:
        return None
    history = issuer_authority.credential_evidence_history(
        selector,
        deployment=deployment,
        issuer_evidence_ref=issuer_evidence_ref,
        verification_key=verification_key,
        now=now,
    )
    if history is None:
        return None
    name = issuer_authority.credential_publication_name(
        selector,
        history,
        issued_at=issued_at,
        evidence_ref=sha256(raw).hexdigest(),
    )
    return (name, raw) if name is not None else None


def _publication_policy(deployment: issuer_authority.DeploymentAuthority) -> str:
    return 'kaori-ssh-evidence-sign-' + deployment.evidence_ref


def _current_publication_issuer(
    selector: ProviderCredentialVersionSelector,
    deployment: issuer_authority.DeploymentAuthority,
    *,
    issued_at: datetime,
    expires_at: datetime,
    now: datetime,
) -> str | None:
    """Return the latest scoped enrollment reference, never a caller-supplied digest."""
    credential = selector.credential
    target = IssuerResolutionTarget(
        credential.integration_instance_id,
        selector.provider_key,
        credential.provider_namespace,
        credential.mount,
        selector.deployment_ref,
        selector.issuer_revision,
    )
    with Session(db.engine, autoflush=False) as session:
        row = _latest_issuer(session, target)
        if row is None:
            return None
        latest, source = row
        key = issuer_candidate_key(target=target, source=source, latest=latest, now=now)
        if (
            key is None
            or latest.approved_at is None
            or not latest.approved_at <= issued_at <= now < expires_at <= latest.effective_until
            or latest.requested_by_user_id != deployment.source_owner_id
            or latest.approved_by_user_id != deployment.checker_id
            or sha256(key.public_bytes_raw()).hexdigest() != deployment.transit.key_sha256
        ):
            return None
        return latest.evidence_ref


def _prepare_with_openbao_transit(
    selector: ProviderCredentialVersionSelector,
    *,
    deployment: issuer_authority.DeploymentAuthority,
    token: str,
    inspection_token: str,
    credential_path: str,
    issued_at: datetime,
    expires_at: datetime,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bytes:
    """Internal adapter for an independently authorized exact-version proof operation.

    No arbitrary statement, endpoint or key parameter. The provider-side
    caller must resolve the active issuer revision and exact credential
    under its own authorized evidence operation before invoking this adapter.
    The returned payload still requires independent attestation.
    """
    return _prepare_exact_openbao_transit(
        selector,
        deployment=deployment,
        token=token,
        inspection_token=inspection_token,
        credential_path=credential_path,
        issued_at=issued_at,
        expires_at=expires_at,
        clock=clock,
    )


def _prepare_exact_openbao_transit(
    selector: ProviderCredentialVersionSelector,
    *,
    deployment: issuer_authority.DeploymentAuthority,
    token: str,
    inspection_token: str,
    credential_path: str,
    issued_at: datetime,
    expires_at: datetime,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    managed_selection=None,
    managed_attempt=None,
    managed_project: str | None = None,
    managed_connection_id: int | None = None,
    operation_current: Callable[[], bool] | None = None,
    isolated_currentness: bool = False,
) -> bytes:
    """Shared private adapter. The managed path derives policy names, never accepts them.

    The legacy entry point cannot select this path. Only a protected producer
    that verifies the independently signed attempt and reserves its nonce may
    invoke it, with fresh committed selection checks at every boundary.
    """
    error = SecretProviderError('Credential evidence signing is unavailable or unqualified.')

    def stage(_label):
        # Legacy callers never load the private development diagnostic module.
        pass

    def keep_stage(function):
        return function

    try:
        if managed_selection is not None:
            from scripts.devcontainer.managed_ssh_evidence_failure_context import mark_stage, preserve_success_stage

            stage = mark_stage
            keep_stage = preserve_success_stage
            stage('transit-prepare')
        statement = provider_credential_version_statement(selector, issued_at=issued_at, expires_at=expires_at)
        binding, scope, credential = deployment.transit, deployment.scope, selector.credential

        issuer_evidence_ref = None
        sign_policy = _publication_policy(deployment)
        lease_deadline = expires_at
        managed_inspection_policy = None
        if type(isolated_currentness) is not bool or (isolated_currentness and managed_selection is None):
            raise error
        if managed_selection is not None:
            from scripts.devcontainer.credential_evidence_intake import PublicationSelection
            from scripts.devcontainer.managed_ssh_evidence_attempt import VerifiedManagedAttempt
            from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan

            if (
                type(managed_selection) is not PublicationSelection
                or type(managed_attempt) is not VerifiedManagedAttempt
                or operation_current is None
                or managed_selection.native != NativeCredentialSelection(selector, deployment, credential_path)
                or (managed_selection.issued_at, managed_selection.expires_at) != (issued_at, expires_at)
                or managed_attempt.cohort_ref != managed_selection.cohort_ref
                or managed_attempt.issuer_ref != managed_selection.issuer_evidence_ref
            ):
                raise error
            managed_plan = managed_evidence_plan(
                managed_selection, project=managed_project, connection_id=managed_connection_id, now=clock()
            )
            if managed_plan.fingerprint != managed_attempt.plan_ref:
                raise error
            sign_policy = managed_plan.roles[0].child_policy
            managed_inspection_policy = managed_plan.roles[1].child_policy
            lease_deadline = min(expires_at, managed_attempt.expires_at)
        elif any(v is not None for v in (managed_attempt, managed_project, managed_connection_id, operation_current)):
            raise error

        @keep_stage
        def current() -> datetime:
            nonlocal issuer_evidence_ref
            stage('transit-current')
            if operation_current is not None and operation_current() is not True:
                raise error
            now = clock()
            if (
                now >= lease_deadline
                or not deployment.issued_at <= issued_at <= now < expires_at <= deployment.expires_at
                or issuer_authority.resolve_deployment_authority(scope, now=now) != deployment
            ):
                raise error
            # The isolated job never mounts database credentials. Its supervised
            # operation_current bridge requalifies the exact committed selection
            # and active issuer in the canonical workspace for each request.
            # Legacy and in-process managed callers retain the direct DB check.
            ref = (
                managed_selection.issuer_evidence_ref
                if isolated_currentness
                else _current_publication_issuer(
                    selector, deployment, issued_at=issued_at, expires_at=expires_at, now=now
                )
            )
            if (
                ref is None
                or (issuer_evidence_ref is not None and ref != issuer_evidence_ref)
                or (managed_selection is not None and ref != managed_selection.issuer_evidence_ref)
            ):
                raise error
            issuer_evidence_ref = ref
            return now

        if (
            statement is None
            or (selector.provider_key, scope.provider_key, binding.provider_key) != ('openbao',) * 3
            or selector.deployment_ref != scope.deployment_ref
            or (credential.integration_instance_id, credential.provider_namespace, credential.mount)
            != (scope.instance_id, scope.provider_namespace, scope.mount)
            or not valid_transit_binding(binding)
            or not isinstance(token, str)
            or not 1 <= len(token) <= 4096
            or not all(33 <= ord(c) <= 126 for c in token)
        ):
            raise error
        current()
        if not isinstance(inspection_token, str) or not inspection_token or inspection_token == token:
            raise error
        metadata_path, data_path, read_policy = _paths(NativeCredentialSelection(selector, deployment, credential_path))
        inspection_policy = 'kaori-ssh-evidence-inspect-' + read_policy.removeprefix('kaori-ssh-read-')
        if managed_inspection_policy is not None:
            inspection_policy = managed_inspection_policy
        root, transport = _transport(binding, root=True), _transport(binding)
        stage('transit-cluster')
        _active_cluster(root, binding)
        key_path = f'{binding.transit_mount}/keys/{binding.key_name}'
        sign_path = f'{binding.transit_mount}/sign/{binding.key_name}'
        stage('transit-sign-identity')
        status, response = transport._request('/v1/auth/token/lookup-self', token=token)
        identity = response.get('data')
        if (
            status != 200
            or not isinstance(identity, dict)
            or identity.get('policies') != [sign_policy]
            or identity.get('identity_policies') not in (None, [])
            or identity.get('renewable') is not False
            or type(identity.get('ttl')) is not int
            or not 0
            < identity['ttl']
            <= min(60 if managed_selection is not None else 300, (lease_deadline - current()).total_seconds())
        ):
            raise error
        stage('transit-sign-capabilities')
        status, response = transport._request(
            '/v1/sys/capabilities-self', method='POST', token=token, payload={'paths': [key_path, sign_path]}
        )
        nested = response.get('data')
        if (
            status != 200
            or (nested if isinstance(nested, dict) else response) != {key_path: ['read'], sign_path: ['update']}
            or (
                isinstance(nested, dict)
                and any(path in response and response[path] != nested[path] for path in (key_path, sign_path))
            )
        ):
            raise error

        def read_public_key() -> bytes:
            if managed_selection is not None:
                current()
            stage('transit-key')
            status, response = transport._request('/v1/' + key_path, token=token)
            key = qualify_transit_public_key(response.get('data'), binding) if status == 200 else None
            if key is None:
                raise error
            return key

        key = read_public_key()
        stage('transit-inspect-identity')
        _qualify_token(
            transport,
            inspection_token,
            policy=inspection_policy,
            deadline=lease_deadline,
            metadata_path=metadata_path,
            data_path=data_path,
        )

        def read_metadata() -> dict:
            if managed_selection is not None:
                current()
            stage('transit-metadata')
            code, body = transport._request('/v1/' + metadata_path, token=inspection_token)
            if code != 200:
                raise error
            return body

        before = read_metadata()
        checked_version = qualify_native_ssh_metadata(selector, before)
        current()
        stage('transit-data')
        code, native_data = transport._request(
            '/v1/' + data_path, token=inspection_token, kv2_version=credential.version
        )
        if code != 200:
            raise error
        qualify_exact_ssh_version(
            selector,
            metadata_before=before,
            data_response=native_data,
            metadata_after=read_metadata(),
            now=current(),
        )
        del native_data
        if managed_selection is not None:
            current()
        stage('transit-sign')
        status, response = transport._request(
            '/v1/' + sign_path,
            method='POST',
            token=token,
            payload={'input': base64.b64encode(statement).decode('ascii'), 'key_version': binding.key_version},
        )
        data = response.get('data')
        if status != 200 or not isinstance(data, dict):
            raise error
        signature = decode_transit_signature(data.get('signature'), key_version=binding.key_version)
        if (
            signature is None
            or read_public_key() != key
            or qualify_native_ssh_metadata(selector, read_metadata()) != checked_version
        ):
            raise error
        stage('transit-readback')
        _active_cluster(root, binding)
        observed_at = current()
        if issuer_evidence_ref is None:
            raise error
        stage('transit-payload')
        payload = prepare_credential_evidence_payload(
            selector,
            deployment=deployment,
            issuer_evidence_ref=issuer_evidence_ref,
            verification_key=Ed25519PublicKey.from_public_bytes(key),
            issuer_signature=signature,
            issued_at=issued_at,
            expires_at=expires_at,
            now=observed_at,
        )
        if payload is None:
            raise error
        return payload
    except Exception:
        # Do not expose provider paths, native responses or credentials.
        raise SecretProviderError('Credential evidence signing is unavailable or unqualified.') from None


def finalize_openbao_credential_evidence(
    selector: ProviderCredentialVersionSelector,
    *,
    deployment: issuer_authority.DeploymentAuthority,
    verification_key: Ed25519PublicKey,
    payload: bytes,
    independent_signature: bytes,
    issued_at: datetime,
    expires_at: datetime,
    now: datetime,
) -> tuple[str, bytes] | None:
    """Verify detached independent attestation and hand off public bytes only.

    Recheck the latest enrolled issuer instead of trusting the reviewed
    payload. Installation into the read-only projection is still performed
    by the separately authorized deployment workflow, not application code.
    """
    if type(payload) is not bytes or not 0 < len(payload) <= 16_384:
        return None
    try:
        reviewed = json.loads(payload)
        if not isinstance(reviewed, dict) or canonical_statement(reviewed) != payload:
            return None
        ref = _current_publication_issuer(selector, deployment, issued_at=issued_at, expires_at=expires_at, now=now)
        sig = reviewed.get('issuer_signature')
        if (
            ref is None
            or ref != reviewed.get('issuer_evidence_ref')
            or not isinstance(sig, str)
            or re.fullmatch(r'[a-f0-9]{128}', sig) is None
        ):
            return None
        artifact = assemble_credential_evidence(
            selector,
            deployment=deployment,
            issuer_evidence_ref=ref,
            verification_key=verification_key,
            issuer_signature=bytes.fromhex(sig),
            independent_signature=independent_signature,
            issued_at=issued_at,
            expires_at=expires_at,
            now=now,
        )
        if artifact is None:
            return None
        envelope = json.loads(artifact[1])
        if canonical_statement(envelope['payload']) != payload:
            return None
        return artifact
    except (ValueError, TypeError, RecursionError, SQLAlchemyError):
        return None
