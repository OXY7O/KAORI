"""Protected, create-only independent VMware network authority key preparation.

The independently authenticated network owner selection is mandatory. Its
native topology can currently report Unknown; identity is not authorization
to assert complete forwarding, to register providers, or to execute anything.
Only a separately signed exact owner approval and existing protected native
root lifecycle may create the dedicated non-exportable key. No signer role,
token, policy, listener, or provider key is installed by this operation.
"""

import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256

from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.combined_vmware_network_source import VMwareSource, _hex, _members
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.native_public_review_primitives import NativeWitnessScope, _scope_valid

KEY = 'vmware-network-policy-v1'
SCHEMA = 'kaori.automation.native_vmware_authority_key_plan.v1'


def _deny():
    return ValueError('Independent VMware authority key setup refused; preserve native target')


@dataclass(frozen=True, slots=True, repr=False)
class VMwareAuthorityKeyPlan:
    scope: NativeWitnessScope
    source: VMwareSource
    deployment_owner: bytes
    independent_owner_ref: str
    mount: str
    issued_at: datetime
    expires_at: datetime
    fingerprint: str
    approval_expires_at: datetime | None = None


def prepare_vmware_authority_key_plan(
    *,
    scope,
    source,
    read_scope,
    read_source,
    read_deployment_owner,
    read_independent_owner_ref,
    read_assets,
    clock,
    issued_at,
    expires_at,
    approval_expires_at=None,
):
    from scripts.devcontainer.native_five_key_offer import valid_window

    try:
        if (
            not _scope_valid(scope)
            or type(source) is not VMwareSource
            or not _hex(source.host_ref)
            or not _hex(source.source_fingerprint)
            or not _hex(source.evidence_ref)
            or source.forwarding != 'unknown'
            or source.complete_enforcement is not False
            or len(source.members) != 3
            or not all(type(t) is datetime and t.utcoffset() == UTC.utcoffset(None) for t in (issued_at, expires_at))
            or not issued_at <= clock() < expires_at
            or not valid_window(issued_at, expires_at, approval_expires_at)
        ):
            raise _deny()
        assets = tuple(m.asset_id for m in _members(source.members))
        if len(set(assets)) != 3:
            raise _deny()
        owner = read_deployment_owner()
        independent = read_independent_owner_ref()
        if (
            type(owner) is not bytes
            or len(owner) != 32
            or not _hex(independent)
            or independent == sha256(owner).hexdigest()
        ):
            raise _deny()
        if (
            read_scope() != scope
            or read_source() != source
            or tuple(sorted(read_assets())) != assets
            or read_deployment_owner() != owner
            or read_independent_owner_ref() != independent
            or not issued_at <= clock() < expires_at
        ):
            raise _deny()
        suffix = scope.project.removeprefix('kaori-dev-fresh-vscode-')
        mount = 'kaori-native-network-owner-' + suffix
        plan = VMwareAuthorityKeyPlan(scope, source, owner, independent, mount, issued_at, expires_at, '', approval_expires_at)
        return VMwareAuthorityKeyPlan(
            scope, source, owner, independent, mount, issued_at, expires_at, _plan_fingerprint(plan), approval_expires_at
        )
    except Exception:
        raise _deny() from None


def _plan_fingerprint(plan):
    from scripts.devcontainer.native_five_key_offer import valid_window

    if (
        type(plan) is not VMwareAuthorityKeyPlan
        or not _scope_valid(plan.scope)
        or type(plan.source) is not VMwareSource
        or not _hex(plan.source.host_ref)
        or not _hex(plan.source.source_fingerprint)
        or not _hex(plan.source.evidence_ref)
        or plan.source.forwarding != 'unknown'
        or plan.source.complete_enforcement is not False
        or _members(plan.source.members) != plan.source.members
        or type(plan.deployment_owner) is not bytes
        or len(plan.deployment_owner) != 32
        or not _hex(plan.independent_owner_ref)
        or plan.independent_owner_ref == sha256(plan.deployment_owner).hexdigest()
        or plan.mount != 'kaori-native-network-owner-' + plan.scope.project.removeprefix('kaori-dev-fresh-vscode-')
        or not all(
            type(t) is datetime and t.utcoffset() == UTC.utcoffset(None) for t in (plan.issued_at, plan.expires_at)
        )
        or not valid_window(plan.issued_at, plan.expires_at, plan.approval_expires_at)
    ):
        raise _deny()
    return sha256(
        canonical_statement(
            dict(
                schema=SCHEMA,
                scope=asdict(plan.scope),
                source=asdict(plan.source),
                deployment_owner=plan.deployment_owner.hex(),
                independent_owner_ref=plan.independent_owner_ref,
                mount=plan.mount,
                key=KEY,
                issued_at=plan.issued_at.isoformat(),
                **({'approval_expires_at': plan.approval_expires_at.isoformat()} if plan.approval_expires_at else {}),
                expires_at=plan.expires_at.isoformat(),
                full_policy_verified=False,
                provider_registration_authorized=False,
                execution_authorized=False,
            )
        )
    ).hexdigest()


def authority_key_approval_payload(plan):
    if (
        type(plan) is not VMwareAuthorityKeyPlan
        or not _scope_valid(plan.scope)
        or plan.mount != 'kaori-native-network-owner-' + plan.scope.project.removeprefix('kaori-dev-fresh-vscode-')
        or type(plan.source) is not VMwareSource
        or not _hex(plan.fingerprint)
        or _plan_fingerprint(plan) != plan.fingerprint
        or type(plan.deployment_owner) is not bytes
        or len(plan.deployment_owner) != 32
        or not _hex(plan.independent_owner_ref)
    ):
        raise _deny()
    return dict(
        schema='kaori.automation.native_vmware_authority_key_approval.v1',
        operation='create_exact_independent_network_authority_key',
        scope=asdict(plan.scope),
        plan_fingerprint=plan.fingerprint,
        deployment_owner=plan.deployment_owner.hex(),
        independent_owner_ref=plan.independent_owner_ref,
        issued_at=plan.issued_at.isoformat(),
        expires_at=plan.expires_at.isoformat(),
        network_authority_key_creation_authorized=True,
        provider_registration_authorized=False,
        full_policy_verified=False,
        execution_authorized=False,
        mutation_authorized=False,
    )


def read_native_authority_public(*, transport, root, plan):
    """Actual native metadata read, only the fixed authority key, never root egress."""
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
        TransitIssuerBinding,
        _decode_canonical,
        qualify_transit_public_key,
    )
    from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
    from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
    from scripts.devcontainer.native_provider_key_bootstrap import require_native_audit
    from scripts.openbao_native_recovery import root_authority

    try:
        authority_key_approval_payload(plan)
        if (
            os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != plan.scope.project
            or os.getenv('KAORI_SERVER_NATIVE_TARGET')
            or transport.endpoint != bootstrap.ENDPOINT
            or transport.namespace
        ):
            raise _deny()

        def current():
            _require_current_cluster(transport, cluster_id=plan.scope.cluster)
            require_native_audit(transport, root)
            root_authority(transport, root)

        def mount_read():
            return bootstrap._read_metadata(transport, root, '/v1/sys/mounts').get(plan.mount + '/')

        def key_read():
            data = bootstrap._data(transport, root, f'/v1/{plan.mount}/keys/{KEY}')
            if type(data) is not dict:
                raise _deny()
            pub = _decode_canonical(data.get('keys', {}).get('1', {}).get('public_key'), 32)
            if pub is None or pub == plan.deployment_owner:
                raise _deny()
            binding = TransitIssuerBinding(
                'openbao', bootstrap.ENDPOINT, plan.scope.cluster, '', plan.mount, KEY, 1, sha256(pub).hexdigest()
            )
            if qualify_transit_public_key(data, binding) != pub:
                raise _deny()
            return NetworkPolicyAuthority(
                pub,
                sha256(
                    canonical_statement(
                        dict(
                            cluster=plan.scope.cluster,
                            mount=plan.mount,
                            key=KEY,
                            version=1,
                        )
                    )
                ).hexdigest(),
                plan.source.source_fingerprint,
            )

        current()
        mounted = mount_read()
        if mounted is None:
            current()
            if mount_read() is not None:
                raise _deny()
            return None
        if type(mounted) is not dict or mounted.get('type') != 'transit':
            raise _deny()
        selected = key_read()
        current()
        if mount_read() != mounted or key_read() != selected:
            raise _deny()
        current()
        return selected
    except Exception:
        raise _deny() from None


def provision_approved_vmware_authority_key(
    *,
    transport,
    root,
    plan,
    read_current_plan,
    read_owner_pin,
    read_approval_wire,
    read_independent_owner_ref,
    clock,
):
    """One create-only isolated native Transit mount+key, no sign/grant."""
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
        TransitIssuerBinding,
        _decode_canonical,
        qualify_transit_public_key,
    )
    from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
    from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
    from scripts.devcontainer.combined_native_witness_producer import _envelope, _valid_signature
    from scripts.devcontainer.native_provider_key_bootstrap import require_native_audit

    try:
        expected = authority_key_approval_payload(plan)

        def target():
            if (
                os.getenv('APP_ENV') != 'development'
                or os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != plan.scope.project
                or os.getenv('KAORI_SERVER_NATIVE_TARGET')
                or transport.endpoint != bootstrap.ENDPOINT
                or transport.namespace
            ):
                raise _deny()

        def approval():
            pin = read_owner_pin()
            wire = read_approval_wire()
            body, sig = _envelope(wire, 4096)
            if (
                pin != plan.deployment_owner
                or body != expected
                or not _valid_signature(body, sig, pin, clock())
                or read_owner_pin() != pin
                or read_approval_wire() != wire
                or read_independent_owner_ref() != plan.independent_owner_ref
            ):
                raise _deny()
            # Approval callbacks are not an authority to use stale evidence.
            if (
                read_current_plan() != plan
                or read_owner_pin() != pin
                or read_approval_wire() != wire
                or read_independent_owner_ref() != plan.independent_owner_ref
                or not plan.issued_at <= clock() < plan.expires_at
            ):
                raise _deny()

        def current():
            target()
            approval()
            _require_current_cluster(transport, cluster_id=plan.scope.cluster)
            require_native_audit(transport, root)
            identity = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
            if type(identity) is not dict or identity.get('policies') != ['root']:
                raise _deny()
            target()
            approval()

        def mount_read():
            return bootstrap._read_metadata(transport, root, '/v1/sys/mounts').get(plan.mount + '/')

        def key_read():
            data = bootstrap._data(transport, root, f'/v1/{plan.mount}/keys/{KEY}')
            if type(data) is not dict:
                raise _deny()
            version = data.get('keys', {}).get('1', {})
            pub = _decode_canonical(version.get('public_key'), 32)
            if pub is None or pub == plan.deployment_owner:
                raise _deny()
            binding = TransitIssuerBinding(
                'openbao', bootstrap.ENDPOINT, plan.scope.cluster, '', plan.mount, KEY, 1, sha256(pub).hexdigest()
            )
            if qualify_transit_public_key(data, binding) != pub:
                raise _deny()
            ref = sha256(
                canonical_statement(dict(cluster=plan.scope.cluster, mount=plan.mount, key=KEY, version=1))
            ).hexdigest()
            return NetworkPolicyAuthority(pub, ref, plan.source.source_fingerprint)

        current()
        if mount_read() is not None:
            raise _deny()  # never overwrite or replay partial mount
        current()
        if mount_read() is not None:
            raise _deny()
        current()
        bootstrap._write(transport, root, '/v1/sys/mounts/' + plan.mount, {'type': 'transit'})
        current()
        mounted = mount_read()
        if type(mounted) is not dict or mounted.get('type') != 'transit':
            raise _deny()
        path = f'/v1/{plan.mount}/keys/{KEY}'
        if bootstrap._data(transport, root, path) is not None:
            raise _deny()
        current()
        if mount_read() != mounted or bootstrap._data(transport, root, path) is not None:
            raise _deny()
        current()
        bootstrap._write(
            transport,
            root,
            path,
            dict(type='ed25519', exportable=False, allow_plaintext_backup=False, derived=False, auto_rotate_period=0),
        )
        current()
        selected = key_read()
        if mount_read() != mounted or key_read() != selected:
            raise _deny()
        current()
        return selected
    except Exception:
        raise _deny() from None
