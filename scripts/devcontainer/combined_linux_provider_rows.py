"""Project native Linux source readbacks into the existing signed witness protocol.

These protected owner-side composition ports accept independently admitted native
source readers, never worker facts or browser input. The actual source
registration, authenticated transport and purpose-specific signer are still
required; no role is added by this module.
"""

from __future__ import annotations

from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology
from app.infrastructure_automation.remote_technical_independent_witness import _dns, _network, _privilege
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_linux_native_sources import (
    _DIGEST,
    DnsObservation,
    EndpointPolicyObservation,
    PrivilegeObservation,
    SourceRefused,
    qualify_binding_shape,
    qualify_path,
)
from scripts.devcontainer.combined_linux_network_authority import verify_network_policy
from scripts.devcontainer.combined_linux_path_policy import NativePathCandidate, packets_for_asset


def _deny():
    return SourceRefused('Native source observations refused')


def expected_bindings(purpose, assets, read_binding):
    values = {asset: read_binding(asset) for asset in assets}
    for asset, binding in values.items():
        qualify_binding_shape(binding, purpose)
        if binding.asset_id != asset:
            raise _deny()
    if len({v.machine_fingerprint for v in values.values()}) != len(values):
        raise _deny()
    return values


def dns_rows(context, read, read_binding):
    """Exact owner-admitted name/policy reader on each host."""
    try:
        admitted = expected_bindings('dns_resolution', context.inventory(), read_binding)
        result = []
        for required in context.dns_requirements:
            value = read(required)
            if (
                type(value) is not DnsObservation
                or value.binding != admitted[required.asset_id]
                or value.name != required.name
                or value.state not in ('resolved', 'unknown')
                or type(value.answers) is not tuple
                or _DIGEST.fullmatch(value.evidence_ref) is None
            ):
                raise _deny()
            result.append(
                {
                    'asset_id': required.asset_id,
                    'name': required.name,
                    'state': value.state,
                    'answers': list(value.answers),
                    'native_evidence_ref': value.evidence_ref,
                }
            )
        if expected_bindings('dns_resolution', context.inventory(), read_binding) != admitted:
            raise _deny()
        _dns(result, context)
        return result
    except (SourceRefused, AutomationPilotDenied, ValueError, TypeError, AttributeError):
        raise _deny() from None


def network_rows(
    context,
    read_endpoint,
    read_external_path,
    read_binding,
    *,
    read_authority=None,
    read_policy=None,
    scope=None,
    clock=None,
    not_before=None,
    not_after=None,
):
    """Prospective end-to-end policy requires independent path and both endpoints."""
    try:
        inventory = context.inventory()
        admitted = expected_bindings('network_path_policy', inventory, read_binding)
        first = {asset: read_endpoint(asset) for asset in sorted(inventory)}
        if any(
            type(value) is not EndpointPolicyObservation
            or value.binding != admitted[asset]
            or 'allowed' in (value.ingress, value.egress)
            for asset, value in first.items()
        ):
            raise _deny()
        paths = assess_technical_topology(inventory, context.topology()).peer_paths
        if any(o.path_candidates for o in first.values()):
            for asset, o in first.items():
                if (
                    type(o.path_candidates) is not tuple
                    or any(
                        type(c) is not NativePathCandidate or c.qualify(source_only=True) != c
                        for c in o.path_candidates
                    )
                    or tuple(c.packet for c in o.path_candidates) != packets_for_asset(inventory, paths, asset)
                ):
                    raise _deny()
        configured = (read_authority, read_policy, scope, clock, not_before, not_after)
        if any(v is not None for v in configured):
            if any(v is None for v in configured) or not all(callable(v) for v in (read_authority, read_policy, clock)):
                raise _deny()
            owner = read_authority()
            wire = read_policy()
            authority_ports = dict(
                authority=owner,
                scope=scope,
                endpoints=first,
                paths=paths,
                inventory=inventory,
                not_before=not_before,
                not_after=not_after,
            )
            effective, signed_external = verify_network_policy(wire, now=clock(), **authority_ports)
        else:
            owner = wire = None
            effective, signed_external = first, {}
        result = []
        external = {}
        for path in paths:
            key = (path.kind, path.source_asset, path.destination_asset, path.protocol, path.port)
            policy = read_external_path(path)
            if policy is not None:
                # Only the separately registered external network authority can
                # contribute forwarding policy. This local Linux source cohort
                # has no such admitted source identity; never promote its read.
                raise _deny()
            external[key] = policy
            state, ref = qualify_path(
                effective[path.source_asset], effective[path.destination_asset], signed_external.get(key), key
            )
            result.append(
                {
                    'kind': path.kind,
                    'source_asset': path.source_asset,
                    'destination_asset': path.destination_asset,
                    'protocol': path.protocol,
                    'port': path.port,
                    'state': state,
                    'native_evidence_ref': ref,
                }
            )
        # Changed native policy is not current authority. No automatic retry.
        if any(read_endpoint(asset) != value for asset, value in first.items()):
            raise _deny()
        for path in paths:
            key = (path.kind, path.source_asset, path.destination_asset, path.protocol, path.port)
            if read_external_path(path) != external[key]:
                raise _deny()
        if expected_bindings('network_path_policy', inventory, read_binding) != admitted:
            raise _deny()
        if owner is not None and (
            read_authority() != owner
            or read_policy() != wire
            or verify_network_policy(wire, now=clock(), **authority_ports) != (effective, signed_external)
        ):
            raise _deny()
        _network(result, context)
        return result
    except (SourceRefused, AutomationPilotDenied, ValueError, TypeError, AttributeError):
        raise _deny() from None


def privilege_rows(review, read, read_binding):
    """The protected reader resolves the admitted principal and actual UID independently."""
    try:
        assets = tuple(host.asset_id for host in review.hosts)
        admitted = expected_bindings('privileged_identity', assets, read_binding)
        result = []
        for host in review.hosts:
            value = read(host)
            if (
                type(value) is not PrivilegeObservation
                or value.binding != admitted[host.asset_id]
                or value.binding.uid != host.effective_uid
                or value.state not in ('eligible', 'unknown')
                or _DIGEST.fullmatch(value.evidence_ref) is None
            ):
                raise _deny()
            result.append(
                {
                    'asset_id': host.asset_id,
                    'effective_uid': host.effective_uid,
                    'state': value.state,
                    'privilege_scope': 'prospective_kubespray_privilege_policy',
                    'native_evidence_ref': value.evidence_ref,
                }
            )
        if expected_bindings('privileged_identity', assets, read_binding) != admitted:
            raise _deny()
        _privilege(result, review)
        return result
    except (SourceRefused, AutomationPilotDenied, ValueError, TypeError, AttributeError):
        raise _deny() from None
