"""Protected installer create-only provider key cohort for four real source identities.

Only an existing, explicitly approved native administrator may provision this
batch. No token creation, signing role, provider registration, key export,
rotation or host execution is granted. Failure preserves the mount and stops;
the same approval cannot repair or overwrite a partially created cohort.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    _decode_canonical,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
from app.integrations.secrets_management.secrets_pki.providers.openbao import (
    native_provider_metadata_identity as metadata,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from scripts.devcontainer.combined_linux_native_sources import PURPOSES, qualify_binding_shape
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.combined_linux_provider_port import source_manifest_fingerprint
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope, _scope_valid

SCHEMA = 'kaori.automation.native_provider_key_bootstrap.v1'


def _deny():
    return ValueError('Independent provider key bootstrap refused; preserve native target')


@dataclass(frozen=True, slots=True, repr=False)
class ProviderKeyBatch:
    scope: NativeWitnessScope
    assets: tuple[str, ...]
    owner_public_key: bytes
    network_authority: NetworkPolicyAuthority
    source_fingerprints: tuple[tuple[str, str], ...]
    mount: str
    issued_at: datetime
    expires_at: datetime
    fingerprint: str


def prepare_provider_key_batch(
    *,
    scope,
    assets,
    read_scope,
    read_assets,
    read_owner_key,
    read_binding,
    read_network_authority,
    clock,
    issued_at,
    expires_at,
):
    """Read-only exact approved inventory and independently authenticated native bindings."""
    try:
        assets = tuple(sorted(assets))
        if (
            not _scope_valid(scope)
            or len(assets) != 3
            or len(set(assets)) != 3
            or read_scope() != scope
            or tuple(sorted(read_assets())) != assets
            or not all(
                type(stamp) is datetime and stamp.utcoffset() == UTC.utcoffset(None)
                for stamp in (issued_at, expires_at)
            )
            or not issued_at <= clock() < expires_at <= issued_at + timedelta(minutes=15)
        ):
            raise _deny()
        owner = read_owner_key()
        authority = read_network_authority()
        if (
            type(owner) is not bytes
            or len(owner) != 32
            or type(authority) is not NetworkPolicyAuthority
            or authority.public_key == owner
        ):
            raise _deny()
        authority.public_payload()
        all_bindings = {}
        fingerprints = {}
        for purpose in sorted(PURPOSES):
            selected = ('reference',) if purpose == 'independent_clock_reference' else assets
            rows = {asset: read_binding(purpose, asset) for asset in selected}
            for asset, row in rows.items():
                qualify_binding_shape(row, purpose)
                if row.asset_id != asset:
                    raise _deny()
            all_bindings[purpose] = rows
            fingerprints[purpose] = source_manifest_fingerprint(
                purpose,
                assets,
                rows.__getitem__,
                network_authority=authority if purpose == 'network_path_policy' else None,
            )
        machines = {asset: all_bindings['dns_resolution'][asset].machine_fingerprint for asset in assets}
        if (
            len(set(machines.values())) != 3
            or any(
                all_bindings[purpose][asset].machine_fingerprint != machines[asset]
                for purpose in ('network_path_policy', 'privileged_identity')
                for asset in assets
            )
            or all_bindings['independent_clock_reference']['reference'].machine_fingerprint in machines.values()
            or len(set(fingerprints.values())) != 4
            or any(
                read_binding(purpose, asset) != row
                for purpose, rows in all_bindings.items()
                for asset, row in rows.items()
            )
            or read_scope() != scope
            or tuple(sorted(read_assets())) != assets
            or read_owner_key() != owner
            or read_network_authority() != authority
            or not issued_at <= clock() < expires_at
        ):
            raise _deny()
        mount = metadata.provider_metadata_contract(scope.project, 'dns_resolution')[2]
        statement = dict(
            schema=SCHEMA,
            scope=asdict(scope),
            assets=list(assets),
            owner_public_key=owner.hex(),
            network_authority=authority.public_payload(),
            source_fingerprints=fingerprints,
            mount=mount,
            keys={
                purpose: metadata.provider_metadata_contract(scope.project, purpose)[3] for purpose in sorted(PURPOSES)
            },
            issued_at=issued_at.isoformat(),
            expires_at=expires_at.isoformat(),
            execution_authorized=False,
            mutation_authorized=False,
            provider_registration_authorized=False,
        )
        return ProviderKeyBatch(
            scope,
            assets,
            owner,
            authority,
            tuple(sorted(fingerprints.items())),
            mount,
            issued_at,
            expires_at,
            sha256(canonical_statement(statement)).hexdigest(),
        )
    except Exception:
        raise _deny() from None


def require_native_audit(transport, root):
    bootstrap._verify_internal_audit(bootstrap._read_metadata(transport, root, '/v1/sys/audit'))


def _read_key(transport, root, plan, purpose):
    _, _, mount, key = metadata.provider_metadata_contract(plan.scope.project, purpose)
    data = bootstrap._data(transport, root, f'/v1/{mount}/keys/{key}')
    if type(data) is not dict:
        raise _deny()
    version = data.get('keys', {}).get('1', {})
    pin = _decode_canonical(version.get('public_key'), 32)
    if pin is None:
        raise _deny()
    binding = TransitIssuerBinding(
        'openbao', bootstrap.ENDPOINT, plan.scope.cluster, '', mount, key, 1, sha256(pin).hexdigest()
    )
    if qualify_transit_public_key(data, binding) != pin:
        raise _deny()
    return dict(
        state='registered',
        public_key=pin.hex(),
        authority_ref=metadata.provider_metadata_reference(plan.scope.project, purpose, plan.scope.cluster),
        source_fingerprint=dict(plan.source_fingerprints)[purpose],
    )


def provision_provider_key_batch(*, transport, root, plan, read_current_plan, read_approval, clock):
    """Create one fresh Transit mount and its four non-exportable v1 keys.

    The mount's presence is the durable one-shot claim. The installer must
    serialize this exact operation under its existing native lifecycle lock;
    no replay or repair of existing/partial native state is permitted.
    Returns only canonical public catalog rows, not enrollment or sign authority.
    """
    try:

        def require_target():
            if (
                type(plan) is not ProviderKeyBatch
                or os.getenv('APP_ENV') != 'development'
                or os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != plan.scope.project
                or os.getenv('KAORI_SERVER_NATIVE_TARGET')
                or transport.endpoint != bootstrap.ENDPOINT
                or transport.namespace
            ):
                raise _deny()

        def current():
            require_target()
            if (
                read_current_plan() != plan
                or read_approval() != plan.fingerprint
                or not plan.issued_at <= clock() < plan.expires_at
            ):
                raise _deny()
            _require_current_cluster(transport, cluster_id=plan.scope.cluster)
            require_native_audit(transport, root)
            identity = bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
            if identity is None or identity.get('policies') != ['root']:
                raise _deny()
            if (
                read_current_plan() != plan
                or read_approval() != plan.fingerprint
                or not plan.issued_at <= clock() < plan.expires_at
            ):
                raise _deny()
            require_target()

        def mount_read():
            return bootstrap._read_metadata(transport, root, '/v1/sys/mounts').get(plan.mount + '/')

        current()
        if mount_read() is not None:
            raise _deny()
        current()
        if mount_read() is not None:
            raise _deny()
        current()
        bootstrap._write(transport, root, '/v1/sys/mounts/' + plan.mount, {'type': 'transit'})
        current()
        observed = mount_read()
        if type(observed) is not dict or observed.get('type') != 'transit':
            raise _deny()
        rows = {}
        excluded = {plan.owner_public_key.hex(), plan.network_authority.public_key.hex()}
        for purpose in sorted(PURPOSES):
            _, _, mount, key = metadata.provider_metadata_contract(plan.scope.project, purpose)
            if mount != plan.mount:
                raise _deny()
            path = f'/v1/{mount}/keys/{key}'
            current()
            if mount_read() != observed or bootstrap._data(transport, root, path) is not None:
                raise _deny()
            current()
            bootstrap._write(
                transport,
                root,
                path,
                {
                    'type': 'ed25519',
                    'exportable': False,
                    'allow_plaintext_backup': False,
                    'derived': False,
                    'auto_rotate_period': 0,
                },
            )
            current()
            row = _read_key(transport, root, plan, purpose)
            if row['public_key'] in excluded:
                raise _deny()
            excluded.add(row['public_key'])
            rows[purpose] = row
        current()
        if mount_read() != observed or any(_read_key(transport, root, plan, p) != row for p, row in rows.items()):
            raise _deny()
        current()
        return rows
    except Exception:
        raise _deny() from None


def provider_key_approval_payload(plan):
    """Exact, time-bounded native-admin decision; contains public data only."""
    if type(plan) is not ProviderKeyBatch:
        raise _deny()
    return dict(
        schema='kaori.automation.native_provider_key_bootstrap_approval.v1',
        operation='create_exact_provider_key_cohort',
        scope=asdict(plan.scope),
        owner_public_key=plan.owner_public_key.hex(),
        plan_fingerprint=plan.fingerprint,
        issued_at=plan.issued_at.isoformat(),
        expires_at=plan.expires_at.isoformat(),
        provider_key_creation_authorized=True,
        provider_registration_authorized=False,
        execution_authorized=False,
        mutation_authorized=False,
    )


def provision_approved_provider_key_batch(
    *,
    transport,
    root,
    plan,
    read_current_plan,
    read_owner_pin,
    read_approval_wire,
    clock,
):
    """Existing installer/native-admin handoff; verify signed owner consent independently."""
    from scripts.devcontainer.combined_native_witness_producer import _envelope, _valid_signature

    expected = provider_key_approval_payload(plan)

    def approval():
        try:
            pin = read_owner_pin()
            wire = read_approval_wire()
            body, sig = _envelope(wire, 4096)
            if (
                pin != plan.owner_public_key
                or body != expected
                or not _valid_signature(body, sig, pin, clock())
                or read_owner_pin() != pin
                or read_approval_wire() != wire
            ):
                raise _deny()
            return plan.fingerprint
        except Exception:
            raise _deny() from None

    approval()
    return provision_provider_key_batch(
        transport=transport,
        root=root,
        plan=plan,
        read_current_plan=read_current_plan,
        read_approval=approval,
        clock=clock,
    )
