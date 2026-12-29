"""Installer-only, create-only managed evidence identity reconciliation.

No runtime caller. The independent installer must provide its protected root,
trust pin, permit and a current authority check. This does not issue tokens,
read material, sign evidence, authorize grants or enable execution.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.bootstrap.ssh_material_broker import _check_role
from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import qualify_transit_public_key
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    WorkloadEnrollment,
    _enrollment,
)
from app.integrations.secrets_management.secrets_pki.providers.ssh_credential_material import (
    qualify_native_ssh_metadata,
)
from app.secrets_pki.native_credential_reader import _paths
from scripts.devcontainer.credential_evidence_intake import PublicationSelection
from scripts.devcontainer.managed_ssh_evidence_plan import (
    ManagedEvidencePlan,
    managed_evidence_plan,
    verify_managed_install_permit,
)


def _deny() -> SecretProviderError:
    return SecretProviderError('Managed SSH evidence installation is unavailable or unqualified.')


def _public_pin(key: rsa.RSAPublicKey) -> str:
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size != 3072:
        raise _deny()
    return sha256(
        key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()


def managed_enrollments(
    plan: ManagedEvidencePlan, selection: PublicationSelection, identities: tuple[rsa.RSAPublicKey, rsa.RSAPublicKey]
) -> tuple[WorkloadEnrollment, WorkloadEnrollment]:
    """Two distinct public keys, JWT mounts and narrowly scoped service issuers."""
    try:
        if (
            type(plan) is not ManagedEvidencePlan
            or len(identities) != 2
            or _public_pin(identities[0]) == _public_pin(identities[1])
        ):
            raise _deny()
        cluster = selection.native.deployment.transit.cluster_id
        result = []
        for role, key in zip(plan.roles, identities, strict=True):
            authority = f'managed-ssh-{role.purpose}-{plan.fingerprint}'
            enrollment = _enrollment(
                authority=authority, cluster_id=cluster, key=key, role='issuer', policy=role.parent_policy
            )
            result.append(
                replace(
                    enrollment,
                    role_config={
                        **enrollment.role_config,
                        'token_type': 'service',
                        'token_ttl': 120,
                        'token_max_ttl': 120,
                        'token_explicit_max_ttl': 120,
                    },
                )
            )
        return result[0], result[1]
    except Exception:
        raise _deny() from None


def install_managed_evidence(
    selection: PublicationSelection,
    *,
    project: str,
    connection_id: int,
    identities: tuple[rsa.RSAPublicKey, rsa.RSAPublicKey],
    raw: bytes,
    pin: bytes,
    source: str,
    image: str,
    transport: KV2HTTPTransport,
    bootstrap_root: str,
    authority_current: Callable[[str], bool],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    require_existing: bool = False,
) -> str:
    """Install absent-only after complete read-before-write; exact complete is a no-op.

    Mixed, invalid, conflicting or unknown metadata refuses without repair.
    After interrupted creation the next invocation refuses partial state.
    The protected installer owns exclusive installation and revalidates the
    signed permit, source, identities and deployment authority at every write.
    """
    try:
        if type(require_existing) is not bool:
            raise _deny()
        initial = clock()
        plan = managed_evidence_plan(selection, project=project, connection_id=connection_id, now=initial)
        enrolled = managed_enrollments(plan, selection, identities)
        cluster = selection.native.deployment.transit.cluster_id
        pins = tuple(map(_public_pin, identities))
        last = initial

        def current():
            nonlocal last
            now = clock()
            if now < last:
                raise _deny()
            last = now
            verified = verify_managed_install_permit(
                raw,
                pin,
                selection=selection,
                plan=plan,
                source=source,
                image=image,
                sign_identity_sha256=pins[0],
                inspect_identity_sha256=pins[1],
                now=now,
            )
            if verified is None or authority_current(verified.evidence_ref) is not True:
                raise _deny()
            native._require_current_cluster(transport, cluster_id=cluster)

        if transport.endpoint != native.ENDPOINT or transport.namespace:
            raise _deny()
        current()
        root = native._data(transport, bootstrap_root, '/v1/auth/token/lookup-self')
        if root is None or root.get('policies') != ['root'] or root.get('identity_policies') not in (None, []):
            raise _deny()
        native._verify_internal_audit(native._read_metadata(transport, bootstrap_root, '/v1/sys/audit'))
        mount = native._read_metadata(transport, bootstrap_root, '/v1/sys/mounts').get('kaori-automation/')
        if not isinstance(mount, dict) or not native._mount_matches(mount, kv=True):
            raise _deny()

        def verify_existing_metadata():
            current()
            binding = selection.native.deployment.transit
            key = native._data(transport, bootstrap_root, f'/v1/{binding.transit_mount}/keys/{binding.key_name}')
            public = qualify_transit_public_key(key, binding)
            if public is None or public.hex() != selection.verification_key_hex:
                raise _deny()
            metadata, _, _ = _paths(selection.native)
            # Only KV metadata, never the data endpoint or private SSH key.
            observed = native._data(transport, bootstrap_root, '/v1/' + metadata)
            qualify_native_ssh_metadata(selection.native.selector, {'data': observed})
            current()

        verify_existing_metadata()

        def snapshot():
            mounts = native._read_metadata(transport, bootstrap_root, '/v1/sys/auth')
            present = []
            for role, enrollment in zip(plan.roles, enrolled, strict=True):
                entry = mounts.get(enrollment.mount + '/')
                if entry is not None and (not isinstance(entry, dict) or entry.get('type') != 'jwt'):
                    raise _deny()
                present.append(entry is not None)
                for path in (
                    '/v1/auth/token/roles/' + role.child_policy,
                    '/v1/sys/policies/acl/' + role.parent_policy,
                    '/v1/sys/policies/acl/' + role.child_policy,
                ):
                    present.append(native._data(transport, bootstrap_root, path) is not None)
            if any(present) and not all(present):
                raise _deny()
            return all(present)

        def verify():
            if not snapshot():
                raise _deny()
            policies = {}
            for role in plan.roles:
                _check_role(transport, bootstrap_root, role)
                policies.update({role.parent_policy: role.parent_acl, role.child_policy: role.child_acl})
            native._verify_runtime_reader_enrollment(transport, bootstrap_root, policies, list(enrolled))
            verify_existing_metadata()

        if snapshot():
            verify()
            return 'complete'
        if require_existing:
            raise _deny()

        current()
        for role, enrollment in zip(plan.roles, enrolled, strict=True):
            for path, body in (
                ('/v1/sys/policies/acl/' + role.parent_policy, {'policy': role.parent_acl}),
                ('/v1/sys/policies/acl/' + role.child_policy, {'policy': role.child_acl}),
                ('/v1/auth/token/roles/' + role.child_policy, role.child_role),
            ):
                current()
                if native._data(transport, bootstrap_root, path) is not None:
                    raise _deny()
                native._write(transport, bootstrap_root, path, body)
            current()
            if enrollment.mount + '/' in native._read_metadata(transport, bootstrap_root, '/v1/sys/auth'):
                raise _deny()
            native._write(transport, bootstrap_root, '/v1/sys/auth/' + enrollment.mount, {'type': 'jwt'})
            for suffix, body in (('/config', enrollment.config), ('/role/' + enrollment.role, enrollment.role_config)):
                current()
                native._write(transport, bootstrap_root, '/v1/auth/' + enrollment.mount + suffix, body)
        verify()
        return 'complete'
    except Exception:
        raise _deny() from None
