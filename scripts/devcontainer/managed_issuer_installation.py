"""Installer-owned, exact create-only native inspection identities.

Only an already authorized independent bootstrap/reconciliation adapter may
supply the transient administrative credential and public leaves. No acquisition
of root, creation of signing keys, user approval, worker start or execution.
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from cryptography.hazmat.primitives import serialization

from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    qualify_transit_public_key,
    valid_transit_binding,
)
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
from app.integrations.secrets_management.secrets_pki.providers.openbao import native_registration as native
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster

_PURPOSES = ('owner', 'checker')
_KEY_PATH = 'kaori-x300-issuer/keys/kubespray-issuer'


def _deny() -> SecretProviderError:
    return SecretProviderError('Managed issuer inspection installation is unqualified; preserve target.')


@dataclass(frozen=True, slots=True, repr=False)
class InspectionIdentity:
    purpose: str
    certificate: str

    @property
    def mount(self) -> str:
        return f'kaori-issuer-{self.purpose}-cert'

    @property
    def policy(self) -> str:
        return f'kaori-issuer-{self.purpose}-native'

    @property
    def acl(self) -> str:
        return bootstrap._policy(
            ('auth/token/lookup-self', ('read',)), ('auth/token/renew-self', ('update',)), (_KEY_PATH, ('read',))
        )

    @property
    def role_payload(self) -> dict:
        return bootstrap._native_registration_role_payload(self.certificate) | {'token_policies': [self.policy]}


def inspection_identity_plan(owner_leaf: str, checker_leaf: str) -> tuple[InspectionIdentity, InspectionIdentity]:
    leaves = tuple(native.exact_registration_leaf(pem) for pem in (owner_leaf, checker_leaf))
    keys = tuple(
        leaf.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        for leaf in leaves
    )
    if keys[0] == keys[1]:
        raise _deny()
    return (
        InspectionIdentity('owner', leaves[0].public_bytes(serialization.Encoding.PEM).decode('ascii')),
        InspectionIdentity('checker', leaves[1].public_bytes(serialization.Encoding.PEM).decode('ascii')),
    )


@dataclass(frozen=True, slots=True, repr=False)
class PossessionIdentity(InspectionIdentity):
    """Only the independently isolated signer job may possess this identity."""

    @property
    def acl(self) -> str:
        return bootstrap._policy(
            ('auth/token/lookup-self', ('read',)),
            ('auth/token/renew-self', ('update',)),
            (_KEY_PATH, ('read',)),
            ('kaori-x300-issuer/sign/kubespray-issuer', ('update',)),
        )


def possession_identity_plan(
    inspection: tuple[InspectionIdentity, InspectionIdentity], possession_leaf: str
) -> PossessionIdentity:
    if (
        type(inspection) is not tuple
        or len(inspection) != 2
        or not all(type(row) is InspectionIdentity for row in inspection)
        or inspection_identity_plan(inspection[0].certificate, inspection[1].certificate) != inspection
    ):
        raise _deny()
    cert = native.exact_registration_leaf(possession_leaf)
    key = cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if any(
        native.exact_registration_leaf(row.certificate)
        .public_key()
        .public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        == key
        for row in inspection
    ):
        raise _deny()
    return PossessionIdentity('possession', cert.public_bytes(serialization.Encoding.PEM).decode('ascii'))


def _authority(transport: KV2HTTPTransport, root: str, binding: TransitIssuerBinding) -> None:
    _require_current_cluster(transport, cluster_id=binding.cluster_id)
    token = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
    if token is None or token.get('policies') != ['root'] or token.get('identity_policies') not in (None, []):
        raise _deny()
    metadata = bootstrap._data(transport, root, '/v1/' + _KEY_PATH)
    if qualify_transit_public_key(metadata, binding) is None:
        raise _deny()


def _pending(transport: KV2HTTPTransport, root: str, plan: tuple[InspectionIdentity, ...]) -> list[tuple[str, dict]]:
    """Read both exact identities before returning any absent-only create actions."""
    auth = bootstrap._read_metadata(transport, root, '/v1/sys/auth')
    pending = []
    for row in plan:
        policy_path = '/v1/sys/policies/acl/' + row.policy
        mount_path = '/v1/sys/auth/' + row.mount
        role_path = f'/v1/auth/{row.mount}/certs/{row.purpose}'
        policy = bootstrap._data(transport, root, policy_path)
        mount = auth.get(row.mount + '/')
        role = bootstrap._data(transport, root, role_path) if mount is not None else None
        if policy is not None and not bootstrap._policy_matches(policy, row.acl):
            raise _deny()
        if mount is not None and (not isinstance(mount, dict) or mount.get('type') != 'cert'):
            raise _deny()
        if mount is not None:
            status, body = transport._request(f'/v1/auth/{row.mount}/certs', method='LIST', token=root)
            if (role is None and (status != 404 and (status != 200 or body.get('data', {}).get('keys') != []))) or (
                role is not None and (status != 200 or body.get('data', {}).get('keys') != [row.purpose])
            ):
                raise _deny()
        if role is not None and (
            policy is None
            or not native.same_registration_leaf(role.get('certificate', ''), row.certificate)
            or any(role.get(name) != value for name, value in row.role_payload.items() if name != 'certificate')
        ):
            raise _deny()
        if policy is None:
            pending.append((policy_path, {'policy': row.acl}))
        if mount is None:
            pending.append((mount_path, {'type': 'cert'}))
        if role is None:
            pending.append((role_path, row.role_payload))
    return pending


def reconcile_managed_inspection(
    transport: KV2HTTPTransport,
    root: str,
    binding: TransitIssuerBinding,
    plan: tuple[InspectionIdentity, InspectionIdentity],
) -> None:
    """Reconcile only exact absent objects; conflicting state is never overwritten.

    Caller owns independent deployment lock/administrative authorization. Never
    invoke from a normal web request; tokens and private leaves stay outside UI.
    """
    if (
        os.getenv('APP_ENV') != 'development'
        or not valid_transit_binding(binding)
        or (
            binding.provider_key,
            binding.endpoint,
            binding.namespace,
            binding.transit_mount,
            binding.key_name,
            binding.key_version,
        )
        != ('openbao', bootstrap.ENDPOINT, '', 'kaori-x300-issuer', 'kubespray-issuer', 1)
        or transport.endpoint != binding.endpoint
        or transport.namespace != binding.namespace
        or type(plan) is not tuple
        or len(plan) != 2
        or not all(isinstance(row, InspectionIdentity) for row in plan)
        or tuple(row.purpose for row in plan) != _PURPOSES
        or inspection_identity_plan(plan[0].certificate, plan[1].certificate) != plan
    ):
        raise _deny()
    try:
        if str(UUID(binding.cluster_id)) != binding.cluster_id:
            raise _deny()
    except (ValueError, AttributeError):
        raise _deny() from None
    _authority(transport, root, binding)
    pending = _pending(transport, root, plan)
    for path, payload in pending:
        _authority(transport, root, binding)
        current = _pending(transport, root, plan)
        # Requalify the complete set before every write; never repair drift or
        # overwrite an object that appeared since the approved create plan.
        if (path, payload) not in current:
            raise _deny()
        bootstrap._write(transport, root, path, payload)
    _authority(transport, root, binding)
    if _pending(transport, root, plan):
        raise _deny()


def reconcile_managed_possession(
    transport: KV2HTTPTransport,
    root: str,
    binding: TransitIssuerBinding,
    inspection: tuple[InspectionIdentity, InspectionIdentity],
    possession: PossessionIdentity,
) -> None:
    """Installer-owned possession identity; never expose this Proxy in the web namespace.

    The caller must have qualified the independent reader pair and own the exact
    deployment installation lock. Conflicting existing ACL/role is a refusal.
    """
    if (
        type(possession) is not PossessionIdentity
        or possession_identity_plan(inspection, possession.certificate) != possession
    ):
        raise _deny()
    if (
        os.getenv('APP_ENV') != 'development'
        or not valid_transit_binding(binding)
        or (
            binding.provider_key,
            binding.endpoint,
            binding.namespace,
            binding.transit_mount,
            binding.key_name,
            binding.key_version,
        )
        != ('openbao', bootstrap.ENDPOINT, '', 'kaori-x300-issuer', 'kubespray-issuer', 1)
        or transport.endpoint != binding.endpoint
        or transport.namespace != binding.namespace
    ):
        raise _deny()
    try:
        if str(UUID(binding.cluster_id)) != binding.cluster_id:
            raise _deny()
    except (ValueError, AttributeError):
        raise _deny() from None
    _authority(transport, root, binding)
    if _pending(transport, root, inspection):
        raise _deny()
    pending = _pending(transport, root, (possession,))
    for path, payload in pending:
        _authority(transport, root, binding)
        if _pending(transport, root, inspection) or (path, payload) not in _pending(transport, root, (possession,)):
            raise _deny()
        bootstrap._write(transport, root, path, payload)
    _authority(transport, root, binding)
    if _pending(transport, root, (*inspection, possession)):
        raise _deny()


def read_startup_managed_leaves() -> tuple[tuple[InspectionIdentity, InspectionIdentity], PossessionIdentity]:
    """Installer-only public leaves delivered by the managed Compose overlay."""
    owner, checker, possession = (
        native.read_public_leaf(f'/run/kaori/issuer-{purpose}-public/client.crt')
        for purpose in ('owner', 'checker', 'possession')
    )
    inspection = inspection_identity_plan(owner, checker)
    return inspection, possession_identity_plan(inspection, possession)


def reconcile_startup_managed_issuer(
    transport: KV2HTTPTransport,
    root: str,
    cluster_id: str,
    plans: tuple[tuple[InspectionIdentity, InspectionIdentity], PossessionIdentity],
) -> None:
    """Called after existing local issuer key creation, before bootstrap root retirement."""
    _require_current_cluster(transport, cluster_id=cluster_id)
    data = bootstrap._data(transport, root, '/v1/' + _KEY_PATH)
    try:
        key = base64.b64decode(data['keys']['1']['public_key'], validate=True)
    except (KeyError, TypeError, ValueError):
        raise _deny() from None
    binding = TransitIssuerBinding(
        'openbao',
        bootstrap.ENDPOINT,
        cluster_id,
        '',
        'kaori-x300-issuer',
        'kubespray-issuer',
        1,
        sha256(key).hexdigest(),
    )
    if qualify_transit_public_key(data, binding) != key:
        raise _deny()
    inspection, possession = plans
    reconcile_managed_inspection(transport, root, binding, inspection)
    reconcile_managed_possession(transport, root, binding, inspection, possession)
