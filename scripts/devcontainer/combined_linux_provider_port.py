"""Native Linux read adapter for the existing independent provider session.

Only a protected installer may compose these ports with authenticated source
readers and the already admitted purpose-specific signer. No public route,
provider registration, key creation, remote login, or arbitrary sign endpoint.
All synchronous native reads must be bounded and complete before returning.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from functools import wraps
from hashlib import sha256
from threading import Lock

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_result import verify_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_witness_authority import (
    PURPOSES,
    qualify_combined_witness_appointment,
)
from app.infrastructure_automation.remote_technical_clock_witness import _windows
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalReview
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_linux_native_sources import ReferenceClockCapture, qualify_binding_shape
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.combined_linux_provider_rows import dns_rows, expected_bindings, network_rows, privilege_rows
from scripts.devcontainer.combined_native_provider_registration import current_native_provider_registry
from scripts.devcontainer.combined_native_provider_session import (
    CLOSE_SCHEMA,
    NativeProviderPorts,
    NativeProviderRequest,
)
from scripts.devcontainer.combined_native_witness_producer import (
    PROVIDER_SCHEMA,
    PROVIDER_START_SCHEMA,
    _current,
    _provider_observations,
    _sign,
    qualify_native_provider_start,
)


def _deny():
    return AutomationPilotDenied('Native Linux provider capture refused')


def source_manifest_fingerprint(purpose, assets, read_binding, *, network_authority=None):
    """Exact owner-enrolled native reader cohort; never bootstraps its trust."""
    assets = tuple(sorted(assets))
    if len(assets) != 3 or len(set(assets)) != 3:
        raise _deny()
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
            raise _deny()
        payload['network_authority'] = network_authority.public_payload()
    return sha256(canonical_statement(payload)).hexdigest()


@dataclass(frozen=True, slots=True, repr=False)
class LinuxProviderReadPorts:
    # Independently authenticated exact current registration, not self-assertion.
    qualify_source: Callable
    read_binding: Callable
    dns: Callable | None = None
    endpoint: Callable | None = None
    external_path: Callable | None = None
    privilege: Callable | None = None
    reference: ReferenceClockCapture | None = None
    network_authority: Callable | None = None
    network_policy: Callable | None = None


def serialized(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        if not self._lock.acquire(blocking=False):
            raise _deny()
        try:
            return method(self, *args, **kwargs)
        finally:
            self._lock.release()

    return call


class LinuxNativeProviderPort:
    """One local, bounded capture with exact existing source/appointment checks."""

    def __init__(self, purpose, *, read_ports, read_registry, read_installation, sign, publish, clock):
        if purpose not in PURPOSES or type(read_ports) is not LinuxProviderReadPorts:
            raise _deny()
        selected = {
            'dns_resolution': ('dns',),
            'network_path_policy': ('endpoint', 'external_path'),
            'privileged_identity': ('privilege',),
            'independent_clock_reference': ('reference',),
        }[purpose]
        supplied = (read_ports.network_authority, read_ports.network_policy)
        if any(v is not None for v in supplied) and (
            purpose != 'network_path_policy' or not all(callable(v) for v in supplied)
        ):
            raise _deny()
        for field in ('dns', 'endpoint', 'external_path', 'privilege', 'reference'):
            value = getattr(read_ports, field)
            if field not in selected and value is not None:
                raise _deny()
            if field in selected and (
                type(value) is not ReferenceClockCapture if field == 'reference' else not callable(value)
            ):
                raise _deny()
        if not all(
            callable(x)
            for x in (
                read_ports.qualify_source,
                read_ports.read_binding,
                read_registry,
                read_installation,
                sign,
                publish,
                clock,
            )
        ):
            raise _deny()
        self.purpose = purpose
        self.read_ports = read_ports
        self.read_registry = read_registry
        self.read_installation = read_installation
        self.sign = sign
        self.publish = publish
        self.clock = clock
        self._lock = Lock()
        self.capture_ref = None
        self.capture_start_at = None
        self.request = None
        self.registration = None
        self._source_bindings = None
        self._network_authority = None
        self.start_wire = self.final_wire = self.close_wire = None
        self.start_sign_attempted = self.final_attempted = self.close_attempted = False

    def _admitted_bindings(self, request):
        assets = tuple(t.asset_id for t in request.targets)
        if self.purpose == 'independent_clock_reference':
            current = {'reference': self.read_ports.read_binding('reference')}
            qualify_binding_shape(current['reference'], self.purpose)
        else:
            current = expected_bindings(self.purpose, assets, self.read_ports.read_binding)
        authority = self.read_ports.network_authority() if self.read_ports.network_authority is not None else None
        if self.read_ports.network_authority is not None and type(authority) is not NetworkPolicyAuthority:
            raise _deny()
        ref = source_manifest_fingerprint(self.purpose, assets, current.__getitem__, network_authority=authority)
        if self._source_bindings is not None and (
            self._source_bindings != current or self._network_authority != authority
        ):
            raise _deny()
        return ref, current, authority

    def _read_network_authority(self):
        if self._network_authority is None or self.read_ports.network_authority() != self._network_authority:
            raise _deny()
        return self._network_authority

    def _read_bound(self, asset):
        if self._source_bindings is None or asset not in self._source_bindings:
            raise _deny()
        value = self._source_bindings[asset]
        if self.read_ports.read_binding(asset) != value:
            raise _deny()
        return value

    def _qualify(self, request):
        if type(request) is not NativeProviderRequest or self.request is not request:
            raise _deny()
        now = self.clock()
        receipt = verify_combined_technical_key_receipt(
            request.receipt_wire,
            binding=request.binding,
            root_key=request.root_key,
            not_before=request.not_before,
            not_after=request.not_after,
            now=now,
        )
        excluded = tuple(set((*request.excluded_keys, request.root_key.public_bytes_raw(), receipt.result_key)))
        pins = _current(request.installation, request.binding, now, self.read_installation, excluded)
        if request.context.fingerprint(request.targets) != request.binding.target_review_fingerprint:
            raise _deny()
        if request.appointment.root_public_key != pins['appointment'].public_key:
            raise _deny()
        appointment = qualify_combined_witness_appointment(
            request.appointment,
            binding=request.binding,
            not_before=request.not_before,
            not_after=request.not_after,
            now=now,
            excluded_keys=excluded,
        )
        if appointment.expires_at > request.installation.expires_at or any(
            (appointment.pins[p].public_key, appointment.pins[p].authority_ref)
            != (pins['witness:' + p].public_key, pins['witness:' + p].authority_ref)
            for p in PURPOSES
        ):
            raise _deny()
        registry = self.read_registry()
        current_native_provider_registry(
            registry,
            request.installation,
            read_registry=self.read_registry,
            read_installation=self.read_installation,
            clock=self.clock,
        )
        registered = [r for r in registry.registrations if r.purpose == self.purpose]
        pin = pins.get('provider:' + self.purpose)
        source_ref, source_bindings, authority = self._admitted_bindings(request)
        if authority is not None and (
            authority.public_key in {*excluded, *(p.public_key for p in pins.values())}
            or authority.authority_ref in {p.authority_ref for p in pins.values()}
        ):
            raise _deny()
        if (
            len(registered) != 1
            or pin is None
            or registered[0].pin != pin
            or self.read_ports.qualify_source() != registered[0]
            or source_ref != registered[0].source_fingerprint
            or self.registration is not None
            and self.registration != registered[0]
        ):
            raise _deny()
        self.registration = registered[0]
        self._source_bindings = source_bindings
        self._network_authority = authority
        return pin, appointment, now

    @serialized
    def start(self, request):
        try:
            if self.request is not None or self.close_attempted:
                raise _deny()
            self.request = request
            pin, appointment, now = self._qualify(request)
            capture = sha256(
                canonical_statement(
                    {
                        'schema': 'kaori.native-linux-capture.v1',
                        'purpose': self.purpose,
                        'binding': request.binding.statement(),
                        'source': self.registration.source_fingerprint,
                        'appointment': request.appointment.expected_fingerprint,
                        'issued_at': now.isoformat(),
                    }
                )
            ).hexdigest()
            payload = {
                'schema': PROVIDER_START_SCHEMA,
                'purpose': self.purpose,
                'binding': request.binding.statement(),
                'context_fingerprint': request.context.fingerprint(request.targets),
                'appointment_fingerprint': request.appointment.expected_fingerprint,
                'provider_authority_ref': pin.authority_ref,
                'native_capture_ref': capture,
                'source_fingerprint': self.registration.source_fingerprint,
                'issued_at': now.isoformat(),
                'expires_at': appointment.expires_at.isoformat(),
                'execution_authorized': False,
                'mutation_authorized': False,
            }
            self._qualify(request)
            self.start_sign_attempted = True
            wire = _sign(payload, self.sign, pin.public_key, now)
            self._qualify(request)
            qualify_native_provider_start(
                wire,
                self.purpose,
                pin,
                binding=request.binding,
                context=request.context,
                targets=request.targets,
                appointment=appointment,
                appointment_fingerprint=request.appointment.expected_fingerprint,
                now=self.clock(),
            )
            if self.purpose == 'independent_clock_reference':
                reference = self._read_bound('reference')
                qualify_binding_shape(reference, self.purpose)
                self.read_ports.reference.arm(
                    reference, tuple(t.asset_id for t in request.targets), capture, int(now.timestamp() * 1000)
                )
            self.capture_ref = capture
            self.capture_start_at = now
            self.start_wire = wire
            return wire
        except Exception:
            raise _deny() from None

    @serialized
    def finish(self, request, start, result_wire):
        try:
            if self.final_attempted or self.close_attempted or self.start_wire is None or start != self.start_wire:
                raise _deny()
            self.final_attempted = True
            pin, appointment, now = self._qualify(request)
            signed = verify_combined_technical_handoff(
                result_wire,
                binding=request.binding,
                targets=request.targets,
                root_key=request.root_key,
                receipt_wire=request.receipt_wire,
                not_before=request.not_before,
                not_after=request.not_after,
                now=now,
            )
            review = RemoteTechnicalReview(tuple(item.technical for item in signed.review.hosts))
            ports = self.read_ports

            def network_guard():
                return None

            if self.purpose == 'dns_resolution':
                observations = dns_rows(request.context, ports.dns, self._read_bound)
            elif self.purpose == 'network_path_policy':
                if self._network_authority is None:
                    observations = network_rows(request.context, ports.endpoint, ports.external_path, self._read_bound)
                else:
                    from scripts.devcontainer.combined_linux_read_ports import read_scope

                    policy_wire = ports.network_policy()

                    def network_guard():
                        # The native rows verifier independently validates the
                        # signature, exact endpoints and policy window. Retain
                        # only that exact wire for this synchronous attempt,
                        # re-read the authority and wire before/after signing.
                        if (
                            self._read_network_authority() != self._network_authority
                            or ports.network_policy() != policy_wire
                        ):
                            raise _deny()
                        payload = json.loads(policy_wire)['payload']
                        if (
                            not request.not_before
                            <= datetime.fromisoformat(payload['issued_at'])
                            <= self.clock()
                            < datetime.fromisoformat(payload['expires_at'])
                            <= request.not_after
                        ):
                            raise _deny()
                        return policy_wire

                    observations = network_rows(
                        request.context,
                        ports.endpoint,
                        ports.external_path,
                        self._read_bound,
                        read_authority=self._read_network_authority,
                        read_policy=network_guard,
                        scope=read_scope(request, self.purpose),
                        clock=self.clock,
                        not_before=request.not_before,
                        not_after=request.not_after,
                    )
            elif self.purpose == 'privileged_identity':
                observations = privilege_rows(review, ports.privilege, self._read_bound)
            else:
                reference = self._read_bound('reference')
                if not ports.reference.matches(reference, tuple(t.asset_id for t in request.targets)):
                    raise _deny()
                observations = ports.reference.rows(self.capture_ref)
            pin, appointment, now = self._qualify(request)
            if self.purpose == 'independent_clock_reference':
                _windows(observations['windows'], request.targets, not_before=self.capture_start_at, issued_at=now)
            payload = {
                'schema': PROVIDER_SCHEMA,
                'purpose': self.purpose,
                'binding': request.binding.statement(),
                'context_fingerprint': request.context.fingerprint(request.targets),
                'result_fingerprint': signed.fingerprint,
                'appointment_fingerprint': request.appointment.expected_fingerprint,
                'start_receipt': start.hex(),
                'provider_authority_ref': pin.authority_ref,
                'issued_at': now.isoformat(),
                'expires_at': appointment.expires_at.isoformat(),
                'observations': observations,
            }
            network_guard()
            wire = _sign(payload, self.sign, pin.public_key, now)
            self._qualify(request)
            network_guard()
            _provider_observations(
                wire,
                self.purpose,
                pin,
                binding=request.binding,
                context=request.context,
                targets=request.targets,
                review=review,
                result=signed.fingerprint,
                appointment=appointment,
                appointment_fingerprint=request.appointment.expected_fingerprint,
                now=self.clock(),
            )
            self.final_wire = wire
            return wire
        except Exception:
            raise _deny() from None

    @serialized
    def close(self, request, start):
        try:
            if self.close_attempted or self.request is not request or start != self.start_wire:
                raise _deny()
            self.close_attempted = True
            # All native calls are synchronous; close forbids further reads.
            if self.read_ports.reference is not None:
                self.read_ports.reference.close()
            if (
                self.registration is None
                or self.start_sign_attempted
                and self.start_wire is None
                or self.read_installation() != request.installation
                or self.read_ports.qualify_source() != self.registration
                or self._admitted_bindings(request)[0] != self.registration.source_fingerprint
            ):
                raise _deny()
            pin = self.registration.pin
            now = self.clock()
            payload = {
                'schema': CLOSE_SCHEMA,
                'purpose': self.purpose,
                'binding': request.binding.statement(),
                'appointment_fingerprint': request.appointment.expected_fingerprint,
                'provider_authority_ref': pin.authority_ref,
                'start_fingerprint': sha256(start).hexdigest() if start is not None else None,
                'state': 'closed',
                'issued_at': now.isoformat(),
                'expires_at': (now + timedelta(seconds=15)).isoformat(),
                'execution_authorized': False,
                'mutation_authorized': False,
            }
            wire = _sign(payload, self.sign, pin.public_key, now)
            if (
                self.read_installation() != request.installation
                or self.read_ports.qualify_source() != self.registration
                or self._admitted_bindings(request)[0] != self.registration.source_fingerprint
            ):
                raise _deny()
            self.close_wire = wire
            return wire
        except Exception:
            raise _deny() from None

    def ports(self):
        return NativeProviderPorts(
            self.start,
            lambda req: self.start_wire if req is self.request else None,
            self.finish,
            lambda req: self.final_wire if req is self.request else None,
            self.publish,
            self.close,
            lambda req: self.close_wire if req is self.request else None,
        )
