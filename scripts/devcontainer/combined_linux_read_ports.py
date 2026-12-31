"""Owner-pinned per-attempt transport composition for existing provider ports.

The independently authenticated owner supplies the exact transport manifest
fingerprint and a current readback. This module does not enroll a source,
create a signer or enable any stock endpoint.
"""

from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.combined_linux_native_sources import PURPOSES, ReferenceClockCapture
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


def transport_manifest_fingerprint(request, purpose, clients):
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
        identities[asset] = {'admission': asdict(admission), 'address': list(client.address)}
    if len({c.admission.server_pin for c in clients.values()}) != len(clients):
        raise _deny()
    server_keys = {c.admission.server_spki for c in clients.values()}
    if len(server_keys) != len(clients) or server_keys & {c.admission.client_spki for c in clients.values()}:
        raise _deny()
    if len({c.admission.binding.machine_fingerprint for c in clients.values()}) != len(clients):
        raise _deny()
    return sha256(
        canonical_statement(
            {'schema': 'kaori.linux-native-read-transport-manifest.v1', 'scope': scope, 'endpoints': identities}
        )
    ).hexdigest()


class BoundReadCohort:
    """Frozen owner-pinned transport manifest and independently current readback."""

    def __init__(self, request, purpose, clients, expected, read_current):
        if not callable(read_current) or type(expected) is not str:
            raise _deny()
        self.request, self.purpose = request, purpose
        self.clients = dict(clients)
        self.expected, self.read_current = expected, read_current
        self.qualify()

    def qualify(self):
        if (
            transport_manifest_fingerprint(self.request, self.purpose, self.clients) != self.expected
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


def bound_read_ports(request, purpose, clients, qualify_source, expected_manifest, read_transport_manifest):
    cohort = BoundReadCohort(request, purpose, clients, expected_manifest, read_transport_manifest)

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
    elif purpose == 'privileged_identity':
        kwargs['privilege'] = cohort.privilege
    elif purpose == 'independent_clock_reference':
        kwargs['reference'] = ReferenceClockCapture(
            cohort.binding('reference'), tuple(t.asset_id for t in request.targets), remote_cohort=cohort
        )
    else:
        raise _deny()
    return LinuxProviderReadPorts(**kwargs)
