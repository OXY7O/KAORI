"""Public exact provider-key cohort plan; no App runtime, native credentials or writes."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256

from scripts.devcontainer.combined_linux_native_sources import PURPOSES, qualify_binding_shape
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.native_public_review_primitives import (
    NativeWitnessScope,
    _scope_valid,
    source_manifest_fingerprint,
)
from scripts.devcontainer.portable_docker import PROJECT

_SHORT = dict(dns_resolution='dns', network_path_policy='network',
              privileged_identity='privilege', independent_clock_reference='clock')


def provider_mount_key(project, purpose):
    if type(project) is not str or PROJECT.fullmatch(project) is None or purpose not in _SHORT:
        raise _deny()
    suffix = project.removeprefix('kaori-dev-fresh-vscode-')
    return f'kaori-native-provider-{suffix}', _SHORT[purpose] + '-source'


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
    approval_expires_at: datetime | None = None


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
    approval_expires_at=None,
):
    """Read-only exact approved inventory and independently authenticated native bindings."""
    from scripts.devcontainer.native_five_key_offer import valid_window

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
            or not issued_at <= clock() < expires_at
            or not valid_window(issued_at, expires_at, approval_expires_at)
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
        mount = provider_mount_key(scope.project, 'dns_resolution')[0]
        statement = dict(
            schema=SCHEMA,
            scope=asdict(scope),
            assets=list(assets),
            owner_public_key=owner.hex(),
            network_authority=authority.public_payload(),
            source_fingerprints=fingerprints,
            mount=mount,
            keys={
                purpose: provider_mount_key(scope.project, purpose)[1] for purpose in sorted(PURPOSES)
            },
            issued_at=issued_at.isoformat(),
            **({'approval_expires_at': approval_expires_at.isoformat()} if approval_expires_at else {}),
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
            approval_expires_at,
        )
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
