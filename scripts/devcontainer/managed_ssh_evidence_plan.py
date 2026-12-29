"""Pure install plan for independent managed SSH evidence producer roles.

No root token, provider call, key access, signature, file write, installation,
grant approval or execution. An exact independently authorized installer must
reconcile these roles and the isolated producer before they can be used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.secrets_pki.issuer_authority import deployment_identity_ref
from app.secrets_pki.native_credential_reader import _paths
from scripts.devcontainer.credential_evidence_intake import (
    PublicationSelection,
    build_proof_delegation_policies,
)

_CHILD_TTL = 60
_PARENT_TTL = 120
_DIGEST = re.compile(r'[a-f0-9]{64}')
_PROJECT = re.compile(r'kaori-dev-fresh-vscode-[a-f0-9]{16}')


@dataclass(frozen=True, slots=True, repr=False)
class EvidenceRole:
    purpose: str
    parent_policy: str
    parent_acl: str
    child_policy: str
    child_acl: str

    @property
    def child_role(self) -> dict[str, object]:
        return {
            'allowed_policies': [self.child_policy],
            'disallowed_policies': ['default'],
            'orphan': False,
            'renewable': False,
            'token_no_default_policy': True,
            'token_explicit_max_ttl': _CHILD_TTL,
            'token_type': 'service',
        }


@dataclass(frozen=True, slots=True, repr=False)
class ManagedEvidencePlan:
    project: str
    connection_id: int
    roles: tuple[EvidenceRole, EvidenceRole]
    fingerprint: str


def _deny() -> ValueError:
    return ValueError('Managed SSH evidence plan is unavailable or unqualified.')


def managed_evidence_plan(
    selection: PublicationSelection, *, project: str, connection_id: int, now: datetime
) -> ManagedEvidencePlan:
    """Derive install-stable roles, not an authorization to produce evidence.

    A new current draft cohort and issuer revision must be requalified by the
    producer on every attempt. Changes to enrolled identity, deployment, key,
    connection or exact credential version require a new installer decision.
    """
    try:
        if (
            type(selection) is not PublicationSelection
            or not isinstance(project, str)
            or _PROJECT.fullmatch(project) is None
            or type(connection_id) is not int
            or not 0 < connection_id <= 2147483647
            or not all(
                _DIGEST.fullmatch(v)
                for v in (selection.cohort_ref, selection.issuer_evidence_ref, selection.verification_key_hex)
            )
        ):
            raise _deny()
        chosen = selection.native
        selector, deployment = chosen.selector, chosen.deployment
        binding, scope = deployment.transit, deployment.scope
        credential = selector.credential
        if (
            binding.endpoint != native.ENDPOINT
            or str(UUID(binding.cluster_id)) != binding.cluster_id
            or scope.deployment_ref != deployment_identity_ref(scope, binding)
            or not _DIGEST.fullmatch(deployment.evidence_ref)
            or sha256(bytes.fromhex(selection.verification_key_hex)).hexdigest() != binding.key_sha256
            or scope.instance_id != credential.integration_instance_id
            or deployment.source_owner_id == deployment.checker_id
            or not chosen.path.startswith('ssh-enrollment/')
            or str(UUID(chosen.path.removeprefix('ssh-enrollment/'))) != chosen.path.removeprefix('ssh-enrollment/')
        ):
            raise _deny()
        old_sign, old_inspect = build_proof_delegation_policies(selection, now=now)
        metadata, data, _ = _paths(chosen)
        scope_digest = sha256(
            canonical_statement(
                {
                    'schema': 'kaori.local.managed_ssh_evidence_scope.v1',
                    'project': project,
                    'connection_id': connection_id,
                    'deployment_ref': scope.deployment_ref,
                    'deployment_evidence_ref': deployment.evidence_ref,
                    'cluster_id': binding.cluster_id,
                    'credential_path_sha256': credential.path_sha256,
                    'credential_version': credential.version,
                    'credential_created_at': credential.provider_created_time,
                    'secret_identity': selector.secret_identity_id,
                    'representation_id': selector.representation_id,
                    'owner_id': deployment.source_owner_id,
                    'checker_id': deployment.checker_id,
                    'key_sha256': binding.key_sha256,
                    'key_version': binding.key_version,
                }
            )
        ).hexdigest()
        common = native._policy(
            ('auth/token/lookup-self', ('read',)),
            ('auth/token/revoke-self', ('update',)),
            ('sys/capabilities-self', ('update',)),
        )
        sign_acl = common + native._policy(
            (f'{binding.transit_mount}/keys/{binding.key_name}', ('read',)),
            (f'{binding.transit_mount}/sign/{binding.key_name}', ('update',)),
        )
        # The legacy recovery token is not reused. Native KV policy itself
        # requires a version parameter and denies every other version.
        inspect_acl = (
            common
            + native._policy((metadata, ('read',)))
            + (
                f'path "{data}" {{ capabilities = ["read"] required_parameters = ["version"] '
                f'allowed_parameters = {{"version" = ["{credential.version}"]}} }}\n'
            )
        )

        def role(purpose: str, child_acl: str) -> EvidenceRole:
            child = f'kaori-managed-ssh-proof-{purpose}-{scope_digest}'
            parent = f'kaori-managed-ssh-issuer-{purpose}-{scope_digest}'
            parent_acl = native._policy(
                ('auth/token/lookup-self', ('read',)),
                ('auth/token/revoke-self', ('update',)),
                ('sys/policies/acl/' + parent, ('read',)),
                ('sys/policies/acl/' + child, ('read',)),
                ('auth/token/roles/' + child, ('read',)),
                ('auth/token/create/' + child, ('update',)),
            )
            return EvidenceRole(purpose, parent, parent_acl, child, child_acl)

        roles = (role('sign', sign_acl), role('inspect', inspect_acl))
        fingerprint = sha256(
            canonical_statement(
                {
                    'schema': 'kaori.local.managed_ssh_evidence_plan.v1',
                    'scope': scope_digest,
                    'legacy_policy_refs': [old_sign.name, old_inspect.name],
                    'parent_ttl': _PARENT_TTL,
                    'roles': [
                        {
                            'purpose': r.purpose,
                            'parent': r.parent_policy,
                            'parent_acl': r.parent_acl,
                            'child': r.child_policy,
                            'child_acl': r.child_acl,
                            'child_role': r.child_role,
                        }
                        for r in roles
                    ],
                }
            )
        ).hexdigest()
        return ManagedEvidencePlan(project, connection_id, roles, fingerprint)
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedManagedInstall:
    plan_fingerprint: str
    source_sha: str
    job_image: str
    sign_identity_sha256: str
    inspect_identity_sha256: str
    expires_at: datetime
    evidence_ref: str


def verify_managed_install_permit(
    raw: bytes,
    pin: bytes,
    *,
    selection: PublicationSelection,
    plan: ManagedEvidencePlan,
    source: str,
    image: str,
    sign_identity_sha256: str,
    inspect_identity_sha256: str,
    now: datetime,
) -> VerifiedManagedInstall | None:
    """Verify independently signed public input; never establish runtime authority.

    The eventual isolated caller must read the pin and permit from the
    protected deployment-owned storage, qualify current committed evidence
    and independently read the installed workflow identities.
    """
    from datetime import timedelta

    from app.secrets_pki.issuer_authority import inspect_signed_authority

    schema = 'kaori.local.managed_ssh_evidence_install.v1'
    try:
        if (
            type(plan) is not ManagedEvidencePlan
            or plan != managed_evidence_plan(selection, project=plan.project, connection_id=plan.connection_id, now=now)
            or re.fullmatch(r'[a-f0-9]{40}', source) is None
            or re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None
            or not all(_DIGEST.fullmatch(v) for v in (sign_identity_sha256, inspect_identity_sha256))
            or sign_identity_sha256 == inspect_identity_sha256
        ):
            return None
        verified = inspect_signed_authority(raw, pin, schema=schema, now=now)
        if verified is None:
            return None
        payload, issued, expires, ref = verified
        expected = {
            'schema': schema,
            'state': 'active',
            'purpose': 'publish-typed-public-ssh-evidence',
            'project': plan.project,
            'connection_id': plan.connection_id,
            'plan_fingerprint': plan.fingerprint,
            'source_sha': source,
            'job_image': image,
            'sign_identity_sha256': sign_identity_sha256,
            'inspect_identity_sha256': inspect_identity_sha256,
            'key_sha256': selection.native.deployment.transit.key_sha256,
            'issued_at': payload['issued_at'],
            'expires_at': payload['expires_at'],
        }
        if (
            canonical_statement(payload) != canonical_statement(expected)
            or not selection.native.deployment.issued_at
            <= issued
            <= now
            < expires
            <= selection.native.deployment.expires_at
            or expires - issued > timedelta(days=30)
        ):
            return None
        return VerifiedManagedInstall(
            plan.fingerprint, source, image, sign_identity_sha256, inspect_identity_sha256, expires, ref
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
