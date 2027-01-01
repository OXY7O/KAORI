"""Owner-pinned per-attempt transport composition for existing provider ports.

The independently authenticated owner supplies the exact transport manifest
fingerprint and a current readback. This module does not enroll a source,
create a signer or enable any stock endpoint.
"""

from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology
from scripts.devcontainer.combined_linux_native_sources import PURPOSES, ReferenceClockCapture
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.combined_linux_path_policy import packets_for_asset
from scripts.devcontainer.combined_linux_provider_port import LinuxProviderReadPorts
from scripts.devcontainer.combined_linux_read_transport import ReadClient
from scripts.devcontainer.combined_native_provider_session import NativeProviderRequest


def _deny():
    return ValueError('Native transport selection refused')


def read_scope(request, purpose):
    if type(request) is not NativeProviderRequest or purpose not in PURPOSES:
        raise _deny()
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.linux-native-read-scope.v1',
                'purpose': purpose,
                'installation': request.installation.fingerprint,
                'binding': request.binding.statement(),
                'context': request.context.fingerprint(request.targets),
                'appointment': request.appointment.expected_fingerprint,
                'receipt': sha256(request.receipt_wire).hexdigest(),
                'not_before': request.not_before.isoformat(),
                'not_after': request.not_after.isoformat(),
            }
        )
    ).hexdigest()


def transport_manifest_fingerprint(request, purpose, clients, *, network_authority=None):
    scope = read_scope(request, purpose)
    assets = tuple(sorted(t.asset_id for t in request.targets))
    expected = {'reference'} if purpose == 'independent_clock_reference' else set(assets)
    if type(clients) is not dict or set(clients) != expected or len(assets) != 3 or len(set(assets)) != 3:
        raise _deny()
    identities = {}
    for asset, client in clients.items():
        if type(client) is not ReadClient:
            raise _deny()
        admission = client.admission
        admission.qualify()
        names = (
            tuple(sorted(r.name for r in request.context.dns_requirements if r.asset_id == asset))
            if purpose == 'dns_resolution'
            else ()
        )
        if (
            admission.scope != scope
            or admission.binding.purpose != purpose
            or admission.binding.asset_id != asset
            or admission.expires_ms > int(request.not_after.timestamp() * 1000)
            or tuple(sorted(admission.dns_names)) != names
        ):
            raise _deny()
        if purpose == 'network_path_policy' and admission.network_paths:
            inventory = request.context.inventory()
            paths = assess_technical_topology(inventory, request.context.topology()).peer_paths
            if admission.network_paths != packets_for_asset(inventory, paths, asset):
                raise _deny()
        identities[asset] = {'admission': asdict(admission), 'address': list(client.address)}
    if (
        purpose == 'network_path_policy'
        and any(c.admission.network_paths for c in clients.values())
        and not all(c.admission.network_paths for c in clients.values())
    ):
        raise _deny()
    if len({c.admission.server_pin for c in clients.values()}) != len(clients):
        raise _deny()
    server_keys = {c.admission.server_spki for c in clients.values()}
    if len(server_keys) != len(clients) or server_keys & {c.admission.client_spki for c in clients.values()}:
        raise _deny()
    if len({c.admission.binding.machine_fingerprint for c in clients.values()}) != len(clients):
        raise _deny()
    payload = dict(schema='kaori.linux-native-read-transport-manifest.v1', scope=scope, endpoints=identities)
    if network_authority is not None:
        if purpose != 'network_path_policy' or type(network_authority) is not NetworkPolicyAuthority:
            raise _deny()
        payload['network_authority'] = network_authority.public_payload()
    return sha256(canonical_statement(payload)).hexdigest()


class BoundReadCohort:
    """Frozen owner-pinned transport manifest and independently current readback."""

    def __init__(
        self,
        request,
        purpose,
        clients,
        expected,
        read_current,
        *,
        read_network_authority=None,
        read_network_policy=None,
    ):
        if not callable(read_current) or type(expected) is not str:
            raise _deny()
        self.request, self.purpose = request, purpose
        self.clients = dict(clients)
        self.expected, self.read_current = expected, read_current
        supplied = (read_network_authority, read_network_policy)
        if any(v is not None for v in supplied) and (
            purpose != 'network_path_policy' or not all(callable(v) for v in supplied)
        ):
            raise _deny()
        self.read_network_authority, self.read_network_policy = supplied
        self._authority = read_network_authority() if read_network_authority is not None else None
        if read_network_authority is not None and type(self._authority) is not NetworkPolicyAuthority:
            raise _deny()
        self.qualify()

    def qualify(self):
        if (
            (self.read_network_authority is not None and self.read_network_authority() != self._authority)
            or transport_manifest_fingerprint(
                self.request, self.purpose, self.clients, network_authority=self._authority
            )
            != self.expected
            or self.read_current() != self.expected
        ):
            raise _deny()

    def binding(self, asset):
        self.qualify()
        return self.clients[asset].admission.binding

    def _call(self, asset, operation, *args):
        self.qualify()
        client = self.clients[asset]
        result = getattr(client, operation)(*args)
        self.qualify()
        return result

    def dns(self, required):
        return self._call(required.asset_id, 'dns', required.name)

    def endpoint(self, asset):
        return self._call(asset, 'endpoint')

    def privilege(self, host):
        return self._call(host.asset_id, 'privilege')

    def clock(self):
        return self._call('reference', 'clock')

    def network_authority(self):
        self.qualify()
        if self._authority is None:
            raise _deny()
        return self._authority

    def network_policy(self):
        self.qualify()
        if self._authority is None:
            raise _deny()
        wire = self.read_network_policy()
        self.qualify()
        if type(wire) is not bytes:
            raise _deny()
        return wire


def bound_read_ports(
    request,
    purpose,
    clients,
    qualify_source,
    expected_manifest,
    read_transport_manifest,
    *,
    read_network_authority=None,
    read_network_policy=None,
):
    cohort = BoundReadCohort(
        request,
        purpose,
        clients,
        expected_manifest,
        read_transport_manifest,
        read_network_authority=read_network_authority,
        read_network_policy=read_network_policy,
    )

    def qualified():
        cohort.qualify()
        registered = qualify_source()
        cohort.qualify()
        return registered

    kwargs = {'qualify_source': qualified, 'read_binding': cohort.binding}
    if purpose == 'dns_resolution':
        kwargs['dns'] = cohort.dns
    elif purpose == 'network_path_policy':
        kwargs.update(endpoint=cohort.endpoint, external_path=lambda path: None)
        if read_network_authority is not None:
            kwargs.update(network_authority=cohort.network_authority, network_policy=cohort.network_policy)
    elif purpose == 'privileged_identity':
        kwargs['privilege'] = cohort.privilege
    elif purpose == 'independent_clock_reference':
        kwargs['reference'] = ReferenceClockCapture(
            cohort.binding('reference'), tuple(t.asset_id for t in request.targets), remote_cohort=cohort
        )
    else:
        raise _deny()
    return LinuxProviderReadPorts(**kwargs)
