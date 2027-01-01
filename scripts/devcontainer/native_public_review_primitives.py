"""Shared exact public-review identity primitives, independent of Flask.

Only read-only binding shape, canonical source fingerprint and scope validation
live here; App credential verification and native key provisioning stay in
their existing protected execution modules.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from uuid import UUID

from scripts.devcontainer.combined_linux_native_sources import SourceRefused, qualify_binding_shape
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.portable_docker import PROJECT

_EE = re.compile(r'sha256:[a-f0-9]{64}')
_HEX = re.compile(r'[a-f0-9]{64}')


def _digest(value):
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


def _deny():
    return SourceRefused('Native source observations refused')


@dataclass(frozen=True, slots=True, repr=False)
class NativeWitnessScope:
    project: str
    cluster: str
    source: str
    image: str
    connection_id: int
    source_review_fingerprint: str
    ee_digest: str


def _scope_valid(scope):
    return (
        type(scope) is NativeWitnessScope
        and type(scope.project) is str
        and PROJECT.fullmatch(scope.project) is not None
        and str(UUID(scope.cluster)) == scope.cluster
        and type(scope.source) is str
        and re.fullmatch(r'[a-f0-9]{40}', scope.source) is not None
        and type(scope.image) is str
        and _EE.fullmatch(scope.image) is not None
        and type(scope.connection_id) is int
        and scope.connection_id > 0
        and _digest(scope.source_review_fingerprint)
        and type(scope.ee_digest) is str
        and _EE.fullmatch(scope.ee_digest) is not None
    )



def expected_bindings(purpose, assets, read_binding):
    values = {asset: read_binding(asset) for asset in assets}
    for asset, binding in values.items():
        qualify_binding_shape(binding, purpose)
        if binding.asset_id != asset:
            raise _deny()
    if len({v.machine_fingerprint for v in values.values()}) != len(values):
        raise _deny()
    return values



def source_manifest_fingerprint(purpose, assets, read_binding, *, network_authority=None, deny=_deny):
    """Exact owner-enrolled native reader cohort; never bootstraps its trust."""
    assets = tuple(sorted(assets))
    if len(assets) != 3 or len(set(assets)) != 3:
        raise deny()
    if purpose == 'independent_clock_reference':
        reference = read_binding('reference')
        qualify_binding_shape(reference, purpose)
        identities = {'reference': asdict(reference)}
    else:
        identities = {asset: asdict(value) for asset, value in expected_bindings(purpose, assets, read_binding).items()}
    payload = dict(
        schema='kaori.linux-native-provider-source.v1',
        purpose=purpose,
        assets=list(assets),
        native_identities=identities,
    )
    if network_authority is not None:
        if purpose != 'network_path_policy' or type(network_authority) is not NetworkPolicyAuthority:
            raise deny()
        payload['network_authority'] = network_authority.public_payload()
    return sha256(canonical_statement(payload)).hexdigest()
