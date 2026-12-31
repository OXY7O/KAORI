"""Single-attempt native provider transport composition.

Each configured port is a private independently admitted source owner. No
provider API, credential, observation or source is registered by this module.
Only actual provider start/final/close signatures and independent readback
are accepted. Unregistered purposes remain Unknown, never simulated facts.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_result import verify_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_witness_authority import (
    PURPOSES,
    qualify_combined_witness_appointment,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_provider_publication import prepare_native_provider_publication
from scripts.devcontainer.combined_native_provider_readback import read_native_provider_receipt
from scripts.devcontainer.combined_native_provider_registration import (
    NativeProviderRegistry,
    current_native_provider_registry,
)
from scripts.devcontainer.combined_native_witness_producer import (
    _current,
    _envelope,
    _valid_signature,
    qualify_native_provider_start,
)

CLOSE_SCHEMA = 'kaori.automation.combined_native_provider_observation_close.v1'


def _deny():
    return AutomationPilotDenied('Native provider lifecycle refused')


@dataclass(frozen=True, slots=True, repr=False)
class NativeProviderRequest:
    installation: object
    appointment: object
    binding: object
    context: object
    targets: tuple
    root_key: object
    receipt_wire: bytes
    not_before: object
    not_after: object
    excluded_keys: tuple[bytes, ...]


@dataclass(frozen=True, slots=True, repr=False)
class NativeProviderPorts:
    start: Callable
    read_started: Callable
    finish: Callable
    read_final: Callable
    publish: Callable
    close: Callable
    read_closed: Callable


class NativeProviderObservationGroup:
    """One protected appointment, exact source registration and bounded lifecycle."""

    def __init__(self, *, ports, read_registrations, read_installation, clock, clock_boundary=None):
        self.ports = dict(ports)
        self.read_registrations = read_registrations
        self.read_installation = read_installation
        self.clock = clock
        if clock_boundary is not None and (
            'independent_clock_reference' not in self.ports or not callable(clock_boundary)
        ):
            raise _deny()
        self._clock_boundary = clock_boundary
        self.request = None
        self.registrations = None
        self.registry = None
        self.attempted = []
        self.starts = {}
        self.closed = {}
        self._finished = False

    def _qualified(self, request):
        if type(request) is not NativeProviderRequest:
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
        app = request.appointment
        if (
            request.context.fingerprint(request.targets) != request.binding.target_review_fingerprint
            or app.root_public_key != pins['appointment'].public_key
        ):
            raise _deny()
        qualified = qualify_combined_witness_appointment(
            app,
            binding=request.binding,
            not_before=request.not_before,
            not_after=request.not_after,
            now=now,
            excluded_keys=excluded,
        )
        if qualified.expires_at > request.installation.expires_at or any(
            (qualified.pins[p].public_key, qualified.pins[p].authority_ref)
            != (pins['witness:' + p].public_key, pins['witness:' + p].authority_ref)
            for p in PURPOSES
        ):
            raise _deny()
        registry = self.read_registrations()
        if type(registry) is not NativeProviderRegistry or self.registry is not None and self.registry != registry:
            raise _deny()
        current_native_provider_registry(
            registry,
            request.installation,
            read_registry=self.read_registrations,
            read_installation=self.read_installation,
            clock=self.clock,
        )
        registered = registry.registrations
        if (
            type(registered) is not tuple
            or len(registered) != len(self.ports)
            or {r.purpose for r in registered} != set(self.ports)
            or any(
                r.purpose not in PURPOSES
                or r.installation_fingerprint != request.installation.fingerprint
                or r.pin != pins['provider:' + r.purpose]
                or not _digest(r.source_fingerprint)
                for r in registered
            )
            or any(type(port) is not NativeProviderPorts for port in self.ports.values())
            or self.registrations is not None
            and registered != self.registrations
        ):
            raise _deny()
        if self.registry is None:
            self.registry = registry
        return registered, pins, qualified

    def begin(self, request):
        try:
            if self.request is not None or self._finished:
                raise _deny()
            self.request = request
            self.registrations, _, _ = self._qualified(request)
            for purpose in sorted(self.ports):
                _, pins, appointment = self._qualified(request)
                port = self.ports[purpose]
                self.attempted.append(purpose)
                wire = port.start(request)
                if type(wire) is not bytes or port.read_started(request) != wire:
                    raise _deny()
                self.starts[purpose] = wire
                start = qualify_native_provider_start(
                    wire,
                    purpose,
                    pins['provider:' + purpose],
                    binding=request.binding,
                    context=request.context,
                    targets=request.targets,
                    appointment=appointment,
                    appointment_fingerprint=request.appointment.expected_fingerprint,
                    now=self.clock(),
                )
                if start['source_fingerprint'] != next(
                    r.source_fingerprint for r in self.registrations if r.purpose == purpose
                ):
                    raise _deny()
                self._qualified(request)
            return tuple(sorted(self.starts))
        except Exception:
            self.abort()
            raise _deny() from None

    def clock_boundary(self, request, alias, phase):
        if (
            self._clock_boundary is None
            or request is not self.request
            or self._finished
            or set(self.starts) != set(self.ports)
            or 'independent_clock_reference' not in self.starts
        ):
            raise _deny()
        return self._clock_boundary(request, alias, phase) is True

    def _close_one(self, purpose):
        if purpose in self.closed:
            return self.closed[purpose]
        self.closed[purpose] = False  # Never repeat an uncertain close.
        request = self.request
        port = self.ports[purpose]
        prior = self.starts.get(purpose)
        try:
            try:
                observed = port.read_started(request)
            except Exception:
                # Even a lost start readback must not suppress one exact close.
                port.close(request, prior)
                return False
            if prior is not None and observed != prior:
                # Close by the exact appointment even if start readback drifted.
                port.close(request, prior)
                return False
            wire = port.close(request, observed)
            if port.read_closed(request) != wire:
                return False
            payload, sig = _envelope(wire, 8192)
            pin = dict(request.installation.pins)['provider:' + purpose]
            issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
            now = self.clock()
            if (
                set(payload)
                != {
                    'schema',
                    'purpose',
                    'binding',
                    'appointment_fingerprint',
                    'provider_authority_ref',
                    'start_fingerprint',
                    'state',
                    'issued_at',
                    'expires_at',
                    'execution_authorized',
                    'mutation_authorized',
                }
                or payload['schema'] != CLOSE_SCHEMA
                or payload['purpose'] != purpose
                or payload['state'] != 'closed'
                or canonical_statement({'binding': payload['binding']})
                != canonical_statement({'binding': request.binding.statement()})
                or payload['appointment_fingerprint'] != request.appointment.expected_fingerprint
                or payload['provider_authority_ref'] != pin.authority_ref
                or payload['start_fingerprint'] != (sha256(observed).hexdigest() if type(observed) is bytes else None)
                or observed is not None
                and type(observed) is not bytes
                or payload['execution_authorized'] is not False
                or payload['mutation_authorized'] is not False
                or not request.not_before <= issued <= now < expires <= issued + timedelta(seconds=30)
                or not _valid_signature(payload, sig, pin.public_key, now)
            ):
                return False
            self.closed[purpose] = True
            return True
        except Exception:
            # Close response or its independent readback is uncertain.
            return False

    def abort(self):
        ok = True
        for purpose in reversed(self.attempted):
            if not self._close_one(purpose):
                ok = False
        self._finished = True
        return ok

    def finalize(self, request, result_wire):
        try:
            if request is not self.request or self._finished or set(self.starts) != set(self.ports):
                raise _deny()
            self._qualified(request)
            signed = verify_combined_technical_handoff(
                result_wire,
                binding=request.binding,
                targets=request.targets,
                root_key=request.root_key,
                receipt_wire=request.receipt_wire,
                not_before=request.not_before,
                not_after=request.not_after,
                now=self.clock(),
            )

            def mounted(purpose):
                return read_native_provider_receipt(
                    installation=request.installation,
                    purpose=purpose,
                    binding=request.binding,
                    context_fingerprint=request.context.fingerprint(request.targets),
                    result_fingerprint=signed.fingerprint,
                )

            if any(mounted(p) is not None for p in sorted(PURPOSES)):
                raise _deny()
            publications = {}
            final_wires = {}

            def prepare(purpose, wire):
                self._qualified(request)
                if self.ports[purpose].read_final(request) != wire:
                    raise _deny()
                payload, _ = _envelope(wire, 32768)
                if payload.get('start_receipt') != self.starts[purpose].hex():
                    raise _deny()
                return prepare_native_provider_publication(
                    installation=request.installation,
                    appointment=request.appointment,
                    purpose=purpose,
                    context=request.context,
                    binding=request.binding,
                    targets=request.targets,
                    result_wire=result_wire,
                    root_key=request.root_key,
                    receipt_wire=request.receipt_wire,
                    provider_wire=wire,
                    not_before=request.not_before,
                    not_after=request.not_after,
                    clock=self.clock,
                    read_current=self.read_installation,
                    excluded_keys=request.excluded_keys,
                )

            for purpose in sorted(self.ports):
                self._qualified(request)
                port = self.ports[purpose]
                if port.read_started(request) != self.starts[purpose]:
                    raise _deny()
                wire = port.finish(request, self.starts[purpose], result_wire)
                publications[purpose] = prepare(purpose, wire)
                final_wires[purpose] = wire
            if not self.abort():
                raise _deny()
            # All native captures are confirmed closed before any public write.
            # Requalification is independent and no lost write is retried.
            for purpose, pub in publications.items():

                def check(purpose=purpose):
                    return prepare(purpose, final_wires[purpose])

                if (
                    self.ports[purpose].publish(request.installation.scope.project, purpose, pub, read_current=check)
                    != 'published'
                    or mounted(purpose) != final_wires[purpose]
                ):
                    raise _deny()
            if any(mounted(p) != final_wires.get(p) for p in sorted(PURPOSES)):
                raise _deny()
            return tuple(sorted(final_wires))
        except Exception:
            self.abort()
            raise _deny() from None
