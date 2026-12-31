"""Optional private source composition for a single protected witness attempt.

No CLI registration, live provider observation or authority is created here.
Only a separately admitted owner may supply the fixed signer/publisher ports.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.bootstrap.combined_technical_witness_readback import (
    ProtectedCombinedWitnessReadback,
    read_protected_combined_witnesses,
)
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_full_preparation import QualifiedFullNativePreparation
from scripts.devcontainer.combined_native_provider_readback import (
    read_native_provider_receipt,
    require_native_provider_mounts,
)
from scripts.devcontainer.combined_native_provider_session import (
    NativeProviderObservationGroup,
    NativeProviderPorts,
    NativeProviderRequest,
)
from scripts.devcontainer.combined_native_witness_installer import (
    NativeWitnessTopology,
    prepare_native_witness_publication,
    qualify_native_witness_topology,
)
from scripts.devcontainer.combined_native_witness_producer import (
    _current,
    prepare_native_witness_appointment,
    produce_native_witness_bundle,
)


def _deny():
    return AutomationPilotDenied('Native technical witness coordination refused')


@dataclass(frozen=True, slots=True, repr=False)
class PreparedNativeWitness:
    installation: object
    appointment: object
    authority: object
    binding: object
    targets: tuple
    context: object
    root_key: Ed25519PublicKey
    receipt_wire: bytes
    not_before: object
    not_after: object
    excluded: tuple[bytes, ...]
    current_authority: object
    provider_request: NativeProviderRequest
    provider_started: tuple[str, ...]
    topology: NativeWitnessTopology


class NativeWitnessCoordinator:
    """Single-use composition of protected owner ports, not a user-facing API."""

    def __init__(
        self,
        *,
        read_installation,
        read_context,
        sign_appointment,
        sign_witness,
        publish_evidence,
        publish_authority,
        clock,
        provider_group=None,
        read_topology=None,
        read_role_mounts=None,
        full_preparation=None,
    ):
        if full_preparation is not None and type(full_preparation) is not QualifiedFullNativePreparation:
            raise _deny()
        self.full_preparation = full_preparation
        self.read_installation = read_installation
        self.read_context = read_context
        self.sign_appointment = sign_appointment
        self.sign_witness = sign_witness
        self.publish_evidence = publish_evidence
        self.publish_authority = publish_authority
        self.clock = clock
        self.provider_group = provider_group
        self.read_topology = read_topology
        self.read_role_mounts = read_role_mounts
        self._provider_attempted = False
        self._provider_cleanup = None
        self._begun = False
        self._finished = False
        self._prepared = None

    def _topology(self, installation, expected=None):
        if self.provider_group is None or not callable(self.read_topology) or not callable(self.read_role_mounts):
            raise _deny()
        actual = self.read_topology()
        if (
            type(actual) is not NativeWitnessTopology
            or actual.installation != installation
            or expected is not None
            and actual != expected
        ):
            raise _deny()
        full = self.full_preparation
        if full is not None and (
            installation.fingerprint != full.installation_fingerprint
            or installation.scope != full.scope
            or actual.registry.fingerprint != full.registry_fingerprint
            or actual.policy_generation != full.policy_generation
            or actual.registry.unavailable != ()
            or tuple(r.purpose for r in actual.registry.registrations) != full.provider_purposes
        ):
            raise _deny()
        return qualify_native_witness_topology(
            actual,
            read_installation=self.read_installation,
            read_registry=self.provider_group.read_registrations,
            clock=self.clock,
            read_role_mounts=self.read_role_mounts,
        )

    def require_full_preparation(self, bound, request_fingerprint, projection):
        """Before fresh measurement, require the current independent installed topology.

        The full owner must provide the exact actual provider adapter group.
        This checks only public readbacks; no observation or signer is invoked.
        """
        full = self.full_preparation
        group = self.provider_group
        if (
            type(full) is not QualifiedFullNativePreparation
            or type(group) is not NativeProviderObservationGroup
            or full.execution_authorized is not False
            or full.mutation_authorized is not False
            or full.full_preflight_verified is not False
            or full.provider_purposes != tuple(sorted(PURPOSES))
            or set(group.ports) != PURPOSES
            or not callable(group._clock_boundary)
            or any(
                type(p) is not NativeProviderPorts
                or any(
                    not callable(getattr(p, name))
                    for name in ('start', 'read_started', 'finish', 'read_final', 'publish', 'close', 'read_closed')
                )
                for p in group.ports.values()
            )
            or len({id(p) for p in group.ports.values()}) != len(PURPOSES)
            or group.registry is not None
            or group._finished
            or group.request is not None
            or group.attempted
        ):
            raise _deny()
        full.require_projection(bound, request_fingerprint, projection, now=self.clock())
        installation = self.read_installation()
        if installation is None or group.read_installation() != installation:
            raise _deny()
        self._topology(installation)
        require_native_provider_mounts(installation.scope.project)
        full.require_projection(bound, request_fingerprint, projection, now=self.clock())
        return full

    def prepare(self, binding, targets, opened, started, current_authority):
        try:
            if self._begun:
                raise _deny()
            self._begun = True
            installation = self.read_installation()
            if installation is None:
                if self.full_preparation is not None:
                    raise _deny()
                return None
            if self.full_preparation is not None:
                self.full_preparation.require_binding(binding, targets)
            if self.provider_group is None:
                raise _deny()
            topology = self._topology(installation)
            require_native_provider_mounts(installation.scope.project)
            authority = current_authority()
            context = self.read_context(authority, binding, targets)
            if (
                context.fingerprint(targets) != binding.target_review_fingerprint
                or topology.policy_generation != context.dns_policy_ref
            ):
                raise _deny()
            if (
                opened.start.authority.root_public_key != authority.result_root_key
                or opened.start.started_at != started.started_at
            ):
                raise _deny()
            root_key = Ed25519PublicKey.from_public_bytes(authority.result_root_key)
            not_before, not_after = started.started_at, started.attempt.consumed.expires_at
            receipt_wire = opened.start.authority.receipt_wire
            key_receipt = verify_combined_technical_key_receipt(
                receipt_wire,
                binding=binding,
                root_key=root_key,
                not_before=not_before,
                not_after=not_after,
                now=self.clock(),
            )
            excluded = (
                authority.result_root_key,
                authority.reviewer_key,
                authority.evidence.observer_key,
                authority.evidence.maker_key,
                authority.evidence.checker_key,
                key_receipt.result_key,
            )
            if any(type(k) is not bytes or len(k) != 32 for k in excluded) or len(set(excluded)) != len(excluded):
                raise _deny()

            def current_installation():
                if current_authority() != authority or self.read_context(authority, binding, targets) != context:
                    raise _deny()
                return self.read_installation()

            appointment = prepare_native_witness_appointment(
                installation=installation,
                binding=binding,
                not_before=not_before,
                not_after=not_after,
                clock=self.clock,
                read_current=current_installation,
                sign_appointment=self.sign_appointment,
                excluded_keys=excluded,
            )
            provider_request = NativeProviderRequest(
                installation,
                appointment,
                binding,
                context,
                targets,
                root_key,
                receipt_wire,
                not_before,
                not_after,
                excluded,
            )
            self._provider_attempted = True
            provider_started = self.provider_group.begin(provider_request)
            if (
                type(provider_started) is not tuple
                or provider_started != tuple(sorted(set(provider_started)))
                or provider_started != tuple(r.purpose for r in topology.registry.registrations)
            ):
                raise _deny()
            _current(installation, binding, self.clock(), current_installation, excluded)
            self._topology(installation, topology)
            self._prepared = PreparedNativeWitness(
                installation,
                appointment,
                authority,
                binding,
                targets,
                context,
                root_key,
                receipt_wire,
                not_before,
                not_after,
                excluded,
                current_authority,
                provider_request,
                provider_started,
                topology,
            )
            return self._prepared
        except Exception:
            self.abort()
            raise _deny() from None

    def reference_boundary(self):
        p = self._prepared
        group = self.provider_group
        if (
            self.full_preparation is None
            or type(p) is not PreparedNativeWitness
            or type(group) is not NativeProviderObservationGroup
            or group._clock_boundary is None
            or self._finished
            or self._provider_cleanup is not None
            or p.provider_request is not group.request
        ):
            raise _deny()

        def acknowledge(alias, phase):
            if (
                self._prepared is not p
                or self._finished
                or self._provider_cleanup is not None
                or not p.not_before <= self.clock() < p.not_after
            ):
                raise _deny()
            return group.clock_boundary(p.provider_request, alias, phase)

        return acknowledge

    def abort(self):
        if not self._provider_attempted:
            return True
        if self._provider_cleanup is None:
            self._provider_cleanup = False
            try:
                self._provider_cleanup = self.provider_group.abort() is True
            except Exception:
                pass
        return self._provider_cleanup

    def complete(self, prepared, result_wire):
        try:
            if self._finished or prepared is not self._prepared or not self._begun:
                raise _deny()
            self._finished = True
            if prepared is None:
                if self.full_preparation is not None or self.read_installation() is not None:
                    raise _deny()
                return None
            p = prepared
            if type(result_wire) is not bytes:
                raise _deny()
            result_fingerprint = sha256(result_wire).hexdigest()

            def current_installation():
                if (
                    p.current_authority() != p.authority
                    or self.read_context(p.authority, p.binding, p.targets) != p.context
                ):
                    raise _deny()
                return self.read_installation()

            def provider(purpose):
                return read_native_provider_receipt(
                    installation=p.installation,
                    purpose=purpose,
                    binding=p.binding,
                    context_fingerprint=p.context.fingerprint(p.targets),
                    result_fingerprint=result_fingerprint,
                )

            def readback():
                return read_protected_combined_witnesses(binding=p.binding, result_fingerprint=result_fingerprint)

            self._topology(p.installation, p.topology)
            if readback() is not None:
                raise _deny()
            _current(p.installation, p.binding, self.clock(), current_installation, p.excluded)
            finalized = self.provider_group.finalize(p.provider_request, result_wire)
            if finalized != p.provider_started:
                raise _deny()
            # A successful group finalization confirms every capture closed.
            self._provider_cleanup = True
            self._topology(p.installation, p.topology)
            _current(p.installation, p.binding, self.clock(), current_installation, p.excluded)
            initial = {purpose: provider(purpose) for purpose in sorted(PURPOSES)}
            if tuple(purpose for purpose, raw in initial.items() if raw is not None) != p.provider_started:
                raise _deny()

            def current_provider(purpose):
                actual = provider(purpose)
                if actual != initial[purpose]:
                    raise _deny()
                return actual

            args = dict(
                installation=p.installation,
                context=p.context,
                binding=p.binding,
                targets=p.targets,
                result_wire=result_wire,
                root_key=p.root_key,
                receipt_wire=p.receipt_wire,
                not_before=p.not_before,
                not_after=p.not_after,
                clock=self.clock,
                read_current=current_installation,
                excluded_keys=p.excluded,
            )
            produced = produce_native_witness_bundle(
                **args, appointment=p.appointment, read_provider=current_provider, sign_witness=self.sign_witness
            )
            if produced is None:
                if self.full_preparation is not None or readback() is not None:
                    raise _deny()
                return None
            publication = prepare_native_witness_publication(**args, produced=produced)

            def current_publication():
                self._topology(p.installation, p.topology)
                _current(p.installation, p.binding, self.clock(), current_installation, p.excluded)
                for purpose in initial:
                    current_provider(purpose)
                return prepare_native_witness_publication(**args, produced=produced)

            if (
                self.publish_evidence(p.installation.scope.project, publication, read_current=current_publication)
                != 'published'
            ):
                raise _deny()
            if (
                self.publish_authority(p.installation.scope.project, publication, read_current=current_publication)
                != 'published'
            ):
                raise _deny()
            actual = readback()
            if (
                type(actual) is not ProtectedCombinedWitnessReadback
                or actual.appointment != produced.appointment
                or actual.bundle_wire != produced.bundle_wire
                or current_publication() != publication
            ):
                raise _deny()
            return actual
        except Exception:
            self.abort()
            raise _deny() from None
