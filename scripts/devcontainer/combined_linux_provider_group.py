"""Protected owner composition of exact per-attempt Linux source transports.

Prequalification reads only independently installed registration. Transport
selection is deferred until an exact qualified appointment/result receipt.
The clock role must bind its capture to an independent observation boundary;
this adapter does not synthesize samples from worker timestamps or start time.
No CLI, endpoint registration, owner key, or live grant is created here.
"""

from __future__ import annotations

import json
import ssl
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_preflight_facts import _qualified_targets
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_linux_endpoint_launcher as endpoint
from scripts.devcontainer import combined_linux_read_transport as transport
from scripts.devcontainer.combined_linux_provider_port import LinuxNativeProviderPort
from scripts.devcontainer.combined_linux_read_ports import bound_read_ports, read_scope, transport_manifest_fingerprint
from scripts.devcontainer.combined_native_provider_registration import (
    NativeProviderRegistration,
    NativeProviderRegistry,
    current_native_provider_registry,
)
from scripts.devcontainer.combined_native_provider_session import (
    NativeProviderObservationGroup,
    NativeProviderPorts,
    NativeProviderRequest,
)
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessInstallation


def _deny():
    return AutomationPilotDenied('Protected Linux provider group unavailable or unqualified')


@dataclass(frozen=True, slots=True, repr=False)
class ProtectedLinuxTransportSelection:
    request: NativeProviderRequest
    purpose: str
    clients: dict
    manifest_fingerprint: str
    read_manifest: Callable
    read_network_authority: Callable | None = None
    read_network_policy: Callable | None = None


@dataclass(frozen=True, slots=True, repr=False)
class ProtectedLinuxTransportFiles:
    """Per-attempt exact installed-owner selection; no transport input from UI."""

    request: NativeProviderRequest
    purpose: str
    root: Path
    manifest_fingerprint: str
    endpoint_fingerprints: dict
    read_current: Callable
    read_owner_key: Callable
    read_network_authority: Callable | None = None
    read_network_policy: Callable | None = None


def read_selected_linux_transport(
    request,
    registration,
    *,
    root,
    expected_manifest,
    expected_endpoints,
    read_current_selection,
    read_owner_key,
    read_network_authority=None,
    read_network_policy=None,
):
    """Read owner-signed endpoint deployments and construct the exact mTLS cohort.

    Root is selected by the protected installed owner, not by a request field.
    Each asset subdirectory holds public deployment.json/ca.crt/client.crt and
    its mode-0600 client.key. Remote config paths in the signed endpoint
    payload are never opened here. The endpoint independently qualifies them.
    No endpoint is started, no key is generated and no observation occurs.
    """
    try:
        if (
            type(request) is not NativeProviderRequest
            or type(registration) is not NativeProviderRegistration
            or registration.installation_fingerprint != request.installation.fingerprint
            or registration.pin != dict(request.installation.pins).get('provider:' + registration.purpose)
            or registration.purpose not in PURPOSES
            or not isinstance(root, Path)
            or not all(callable(v) for v in (read_current_selection, read_owner_key))
            or type(expected_endpoints) is not dict
            or not transport._hex(expected_manifest)
        ):
            raise _deny()
        purpose = registration.purpose
        _qualified_targets(request.targets)
        scope = read_scope(request, purpose)
        assets = {'reference'} if purpose == 'independent_clock_reference' else {t.asset_id for t in request.targets}
        digests = dict(expected_endpoints)
        if set(digests) != assets or any(not transport._hex(value) for value in digests.values()):
            raise _deny()
        owner = request.installation.deployment_root
        key = Ed25519PublicKey.from_public_bytes(owner)
        root_identity = endpoint._identity(root)
        if stat.S_IMODE(root.stat().st_mode) != 0o700:
            raise _deny()
        snapshot = {}
        clients = {}

        def current_selection():
            if (
                read_current_selection() != (expected_manifest, digests)
                or read_owner_key() != owner
                or endpoint._identity(root) != root_identity
                or stat.S_IMODE(root.stat().st_mode) != 0o700
            ):
                raise _deny()

        def read_endpoint(asset):
            directory = root / asset
            identity = endpoint._identity(directory)
            if stat.S_IMODE(directory.stat().st_mode) != 0o700:
                raise _deny()
            files = {name: directory / name for name in ('deployment.json', 'ca.crt', 'client.crt', 'client.key')}
            before = {name: endpoint._file(path, private=name == 'client.key') for name, path in files.items()}
            raw = endpoint._public(files['deployment.json'])
            if sha256(raw).hexdigest() != digests[asset]:
                raise _deny()
            envelope = json.loads(raw)
            if (
                type(envelope) is not dict
                or set(envelope) != {'payload', 'signature'}
                or transport._canonical(envelope) != raw
            ):
                raise _deny()
            payload = envelope['payload']
            key.verify(bytes.fromhex(envelope['signature']), transport._canonical(payload))
            if (
                type(payload) is not dict
                or set(payload)
                != {
                    'schema',
                    'installation_fingerprint',
                    'provider_source_fingerprint',
                    'transport_manifest_fingerprint',
                    'admission',
                    'address',
                    'ca_sha256',
                    'config_dir',
                    'config_identity',
                    'claims_dir',
                    'claims_identity',
                    'read_count',
                    'execution_authorized',
                    'mutation_authorized',
                }
                or payload['schema'] != endpoint.SCHEMA
                or payload['installation_fingerprint'] != request.installation.fingerprint
                or payload['provider_source_fingerprint'] != registration.source_fingerprint
                or payload['transport_manifest_fingerprint'] != expected_manifest
                or payload['execution_authorized'] is not False
                or payload['mutation_authorized'] is not False
            ):
                raise _deny()
            admission = endpoint._admission(payload['admission'])
            count = {
                'dns_resolution': len(admission.dns_names),
                'network_path_policy': 2,
                'privileged_identity': 1,
                'independent_clock_reference': 6,
            }[purpose]
            address = endpoint._address(tuple(payload['address']))
            ca = endpoint._public(files['ca.crt']).decode('ascii')
            if (
                admission.binding.purpose != purpose
                or admission.binding.asset_id != asset
                or admission.scope != scope
                or type(payload['read_count']) is not int
                or payload['read_count'] != count
                or count < 1
                or ca.count('-----BEGIN CERTIFICATE-----') != 1
                or sha256(ssl.PEM_cert_to_DER_cert(ca)).hexdigest() != payload['ca_sha256']
                or endpoint._identity(directory) != identity
                or any(
                    endpoint._file(path, private=name == 'client.key') != before[name] for name, path in files.items()
                )
            ):
                raise _deny()
            return (identity, before, raw), admission, address, files

        current_selection()
        for asset in sorted(assets):
            row, admission, address, files = read_endpoint(asset)
            snapshot[asset] = row
            clients[asset] = transport.ReadClient(
                admission,
                files['ca.crt'],
                files['client.crt'],
                files['client.key'],
                address,
            )

        authority = read_network_authority() if read_network_authority is not None else None
        if (read_network_authority is None) != (read_network_policy is None):
            raise _deny()

        def current_manifest():
            try:
                current_selection()
                if (
                    any(read_endpoint(asset)[0] != snapshot[asset] for asset in sorted(assets))
                    or (read_network_authority is not None and read_network_authority() != authority)
                    or transport_manifest_fingerprint(request, purpose, clients, network_authority=authority)
                    != expected_manifest
                ):
                    raise _deny()
                current_selection()
                return expected_manifest
            except Exception:
                raise _deny() from None

        current_manifest()
        return ProtectedLinuxTransportSelection(
            request,
            purpose,
            clients,
            expected_manifest,
            current_manifest,
            read_network_authority,
            read_network_policy,
        )
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class ProtectedLinuxProviderRole:
    registration: NativeProviderRegistration
    read_registration: Callable
    read_transport: Callable
    sign: Callable
    publish: Callable


@dataclass(frozen=True, slots=True, repr=False)
class ProtectedLinuxProviderFactory:
    roles: dict
    read_registry: Callable

    def build(self, *, expected_installation, expected_registry, read_installation, clock):
        """Construct an unused full group. No per-attempt transport or sign call."""
        try:
            if (
                type(self.roles) is not dict
                or set(self.roles) != PURPOSES
                or not all(callable(v) for v in (self.read_registry, read_installation, clock))
            ):
                raise _deny()
            roles = dict(self.roles)
            for p, role in roles.items():
                if (
                    type(role) is not ProtectedLinuxProviderRole
                    or type(role.registration) is not NativeProviderRegistration
                    or role.registration.purpose != p
                    or role.registration.installation_fingerprint != expected_installation
                    or not all(
                        callable(v) for v in (role.read_registration, role.read_transport, role.sign, role.publish)
                    )
                ):
                    raise _deny()
            if any(len({id(getattr(r, attr)) for r in roles.values()}) != len(roles) for attr in ('sign', 'publish')):
                raise _deny()
            installation = read_installation()
            registry = self.read_registry()
            if (
                type(installation) is not NativeWitnessInstallation
                or installation.fingerprint != expected_installation
                or type(registry) is not NativeProviderRegistry
                or registry.fingerprint != expected_registry
                or registry.unavailable != ()
                or {r.purpose: r for r in registry.registrations}
                != {purpose: role.registration for purpose, role in roles.items()}
            ):
                raise _deny()

            def current_installation():
                actual = read_installation()
                if actual != installation:
                    raise _deny()
                return actual

            def current_registry():
                actual = self.read_registry()
                if (
                    actual != registry
                    or any(role.read_registration() != role.registration for role in roles.values())
                    or current_installation() != installation
                ):
                    raise _deny()
                return actual

            current_native_provider_registry(
                registry,
                installation,
                read_registry=current_registry,
                read_installation=current_installation,
                clock=clock,
            )
            adapters = {
                purpose: _DeferredRole(purpose, role, installation, current_registry, current_installation, clock)
                for purpose, role in roles.items()
            }
            return NativeProviderObservationGroup(
                ports={purpose: adapter.ports() for purpose, adapter in adapters.items()},
                read_registrations=current_registry,
                read_installation=current_installation,
                clock=clock,
                clock_boundary=adapters['independent_clock_reference'].clock_boundary,
            )
        except Exception:
            raise _deny() from None


class _DeferredRole:
    """Exactly one selection/launch attempt. Uncertain start cannot be replayed."""

    def __init__(self, purpose, role, installation, registry, read_installation, clock):
        self.purpose, self.role = purpose, role
        self.installation, self.registry = installation, registry
        self.read_installation, self.clock = read_installation, clock
        self.request = None
        self.delegate = None

    def _registration(self):
        if self.role.read_registration() != self.role.registration or self.registry() is None:
            raise _deny()
        return self.role.registration

    def start(self, request):
        try:
            if (
                self.request is not None
                or type(request) is not NativeProviderRequest
                or request.installation != self.installation
                or self.read_installation() != self.installation
            ):
                raise _deny()
            self.request = request
            self._registration()
            selection = self.role.read_transport(request)
            if type(selection) is ProtectedLinuxTransportFiles:
                if selection.request is not request or selection.purpose != self.purpose:
                    raise _deny()
                selection = read_selected_linux_transport(
                    request,
                    self.role.registration,
                    root=selection.root,
                    expected_manifest=selection.manifest_fingerprint,
                    expected_endpoints=selection.endpoint_fingerprints,
                    read_current_selection=selection.read_current,
                    read_owner_key=selection.read_owner_key,
                    read_network_authority=selection.read_network_authority,
                    read_network_policy=selection.read_network_policy,
                )
            if (
                type(selection) is not ProtectedLinuxTransportSelection
                or selection.request is not request
                or selection.purpose != self.purpose
                or type(selection.clients) is not dict
            ):
                raise _deny()
            ports = bound_read_ports(
                request,
                self.purpose,
                selection.clients,
                self._registration,
                selection.manifest_fingerprint,
                selection.read_manifest,
                read_network_authority=selection.read_network_authority,
                read_network_policy=selection.read_network_policy,
            )
            self.delegate = LinuxNativeProviderPort(
                self.purpose,
                read_ports=ports,
                read_registry=self.registry,
                read_installation=self.read_installation,
                sign=self.role.sign,
                publish=self.role.publish,
                clock=self.clock,
            )
            return self.delegate.start(request)
        except Exception:
            raise _deny() from None

    def _read(self, request, field):
        if request is not self.request or self.delegate is None:
            return None
        return getattr(self.delegate, field)

    def clock_boundary(self, request, alias, phase):
        # Only the exact protected owner-side client passes these phases from
        # the qualified synchronous action. Never accepts a supplied time.
        if (
            self.purpose != 'independent_clock_reference'
            or request is not self.request
            or self.delegate is None
            or self.delegate.start_wire is None
            or self.delegate.close_attempted
            or self.delegate.final_attempted
            or phase not in ('begin', 'end')
        ):
            raise _deny()
        targets = {target.alias: target.asset_id for target in request.targets}
        if alias not in targets or not request.not_before <= self.clock() < request.not_after:
            raise _deny()
        self._registration()
        reference = self.delegate.read_ports.reference
        if phase == 'begin':
            reference.begin(targets[alias])
        else:
            reference.end(targets[alias])
        return True

    def finish(self, request, start, result_wire):
        if request is not self.request or self.delegate is None:
            raise _deny()
        return self.delegate.finish(request, start, result_wire)

    def close(self, request, start):
        if request is not self.request or self.delegate is None:
            raise _deny()
        return self.delegate.close(request, start)

    def publish(self, project, purpose, pub, *, read_current):
        if (
            self.delegate is None
            or self.delegate.close_wire is None
            or self.delegate.final_wire is None
            or purpose != self.purpose
            or project != self.installation.scope.project
        ):
            raise _deny()
        self._registration()
        return self.delegate.publish(project, purpose, pub, read_current=read_current)

    def ports(self):
        return NativeProviderPorts(
            self.start,
            lambda req: self._read(req, 'start_wire'),
            self.finish,
            lambda req: self._read(req, 'final_wire'),
            self.publish,
            self.close,
            lambda req: self._read(req, 'close_wire'),
        )


@dataclass(frozen=True, slots=True, repr=False)
class PublicEndpointDelivery:
    ca_cert: bytes
    server_cert: bytes
    deployment: bytes


@dataclass(frozen=True, slots=True, repr=False)
class PreparedOwnerTransportCohort:
    manifest: str
    digests: dict
    deliveries: dict


def _qualify_owner_attempt_time(request):
    now = datetime.fromtimestamp(transport._now() / 1000, UTC)
    if not request.not_before <= now < request.not_after:
        raise _deny()


def owner_transport_offer_fingerprint(request, registration, offers, *, network_authority=None):
    """Exact already enrolled source, attempt and authenticated endpoint CSR cohort."""
    from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology
    from scripts.devcontainer import combined_linux_endpoint_credentials as tls
    from scripts.devcontainer.combined_linux_path_policy import packets_for_asset
    from scripts.devcontainer.combined_linux_provider_port import source_manifest_fingerprint

    if (
        type(request) is not NativeProviderRequest
        or type(registration) is not NativeProviderRegistration
        or registration.installation_fingerprint != request.installation.fingerprint
        or registration.pin != dict(request.installation.pins).get('provider:' + registration.purpose)
        or registration.purpose not in PURPOSES
        or type(offers) is not dict
    ):
        raise _deny()
    _qualify_owner_attempt_time(request)
    _qualified_targets(request.targets)
    purpose = registration.purpose
    scope = read_scope(request, purpose)
    inventory = request.context.inventory()
    assets = {'reference'} if purpose == 'independent_clock_reference' else set(inventory)
    if set(offers) != assets or (purpose == 'network_path_policy') != (network_authority is not None):
        raise _deny()
    paths = assess_technical_topology(inventory, request.context.topology()).peer_paths
    refs = {}
    for asset, offer in sorted(offers.items()):
        refs[asset] = tls.offer_fingerprint(offer)
        selection = offer.selection
        names = (
            tuple(sorted(r.name for r in request.context.dns_requirements if r.asset_id == asset))
            if purpose == 'dns_resolution'
            else ()
        )
        if (
            selection.scope != scope
            or selection.binding.asset_id != asset
            or selection.binding.purpose != purpose
            or selection.expires_ms > int(request.not_after.timestamp() * 1000)
            or selection.dns_names != names
            or (purpose != 'independent_clock_reference' and selection.address[0] != inventory[asset]['address'])
            or (
                purpose == 'independent_clock_reference'
                and selection.address[0] in {v['address'] for v in inventory.values()}
            )
            or (purpose == 'privileged_identity' and selection.policy_reader_uid is None)
            or selection.network_paths
            != (packets_for_asset(inventory, paths, asset) if purpose == 'network_path_policy' else ())
        ):
            raise _deny()
    if (
        source_manifest_fingerprint(
            purpose,
            tuple(inventory),
            lambda asset: offers[asset].selection.binding,
            network_authority=network_authority,
        )
        != registration.source_fingerprint
    ):
        raise _deny()
    _qualify_owner_attempt_time(request)
    return sha256(
        transport._canonical(
            dict(
                schema='kaori.native-owner-transport-offer.v1',
                installation=request.installation.fingerprint,
                source=registration.source_fingerprint,
                scope=scope,
                offers=refs,
                execution_authorized=False,
                mutation_authorized=False,
            )
        )
    ).hexdigest()


def prepare_owner_transport_cohort(
    request,
    registration,
    offers,
    *,
    root,
    read_current,
    read_approval,
    read_registration,
    read_owner_pin,
    sign,
    read_network_authority=None,
):
    """Stock protected owner preparation after exact independent transcript approval.

    Prepare public deliveries for existing authenticated endpoints, private
    client material in the owner directory and signed exact current manifest.
    No service launch, grant, provider key or execution permission is created.
    """
    from scripts.devcontainer import combined_linux_endpoint_credentials as tls

    try:
        authority = read_network_authority() if callable(read_network_authority) else None
        expected = owner_transport_offer_fingerprint(request, registration, offers, network_authority=authority)
        owner = request.installation.deployment_root
        identity = tls._protected(root)
        snapshot = dict(offers)

        def current():
            if (
                read_current() != snapshot
                or read_approval() != expected
                or read_registration() != registration
                or read_owner_pin() != owner
                or tls._protected(root) != identity
                or (callable(read_network_authority) and read_network_authority() != authority)
                or owner_transport_offer_fingerprint(request, registration, snapshot, network_authority=authority)
                != expected
            ):
                raise _deny()

        current()
        if list(root.iterdir()):
            raise _deny()
        materials = {}
        clients = {}
        for asset, offer in sorted(snapshot.items()):
            current()
            directory = root / asset
            directory.mkdir(mode=0o700, exist_ok=False)

            def read_offer():
                current()
                return snapshot[asset]

            def approved_offer():
                current()
                return tls.offer_fingerprint(offer)

            material = tls.prepare_owner_tls_material(
                offer, directory, read_current=read_offer, read_approval=approved_offer
            )
            materials[asset] = material
            clients[asset] = transport.ReadClient(
                material.admission,
                directory / 'ca.crt',
                directory / 'client.crt',
                directory / 'client.key',
                offer.selection.address,
            )
        current()
        manifest = transport_manifest_fingerprint(request, registration.purpose, clients, network_authority=authority)
        deliveries = {}
        digests = {}
        for asset, offer in sorted(snapshot.items()):
            current()
            material = materials[asset]
            args = dict(
                installation_fingerprint=request.installation.fingerprint,
                provider_source_fingerprint=registration.source_fingerprint,
                manifest_fingerprint=manifest,
            )
            statement = tls.owner_deployment_statement(offer, material, **args)
            approval = sha256(statement).hexdigest()

            def read_exact():
                current()
                if (
                    transport_manifest_fingerprint(request, registration.purpose, clients, network_authority=authority)
                    != manifest
                ):
                    raise _deny()
                _qualify_owner_attempt_time(request)
                return offer, material

            def approve_exact():
                read_exact()
                return approval

            wire = tls.sign_owner_endpoint_deployment(
                offer,
                material,
                **args,
                owner_pin=owner,
                read_current=read_exact,
                read_approval=approve_exact,
                sign=sign,
            )
            current()
            directory = root / asset
            tls._create(directory, 'deployment.json', wire, tls._protected(directory))
            digests[asset] = sha256(wire).hexdigest()
            deliveries[asset] = PublicEndpointDelivery(material.ca_cert, material.server_cert, wire)
        current()
        return PreparedOwnerTransportCohort(manifest, digests, deliveries)
    except Exception:
        raise _deny() from None
