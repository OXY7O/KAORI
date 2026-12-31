"""Private full-native controller composition, not an installed entry point.

Only a future separately admitted deployment owner can supply these fixed
ports from protected installed readbacks and native identities. No browser or
CLI can select ports or register a provider. A signed installation by itself
does not create a request or permission to execute an attempt.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_linux_provider_group import ProtectedLinuxProviderFactory
from scripts.devcontainer.combined_native_full_preparation import qualify_full_native_preparation
from scripts.devcontainer.combined_native_full_selection_install import (
    full_selection_record,
    read_protected_full_selection,
)
from scripts.devcontainer.combined_native_installation_package import NativeInstallationIntent
from scripts.devcontainer.combined_native_policy_review_install import (
    bind_native_policy_reader,
    qualify_native_policy_reader_scope,
)
from scripts.devcontainer.combined_native_provider_session import NativeProviderObservationGroup
from scripts.devcontainer.combined_native_source_active_selection import (
    bind_active_source_package_read_ports,
    require_active_package_selection,
)
from scripts.devcontainer.combined_native_witness_coordinator import NativeWitnessCoordinator


@dataclass(frozen=True, slots=True, repr=False)
class ProtectedFullNativeControllerPorts:
    package_read_ports: dict
    read_projection: Callable
    read_role_mounts: Callable
    read_installation: Callable
    read_topology: Callable
    read_context: Callable
    sign_appointment: Callable
    sign_witness: Callable
    publish_evidence: Callable
    publish_authority: Callable
    provider_group: NativeProviderObservationGroup | None = None
    provider_factory: ProtectedLinuxProviderFactory | None = None


def _deny():
    return AutomationPilotDenied('Protected full-native controller ports unavailable or unqualified')


def prepare_protected_full_coordinator(*, bound, deployment, request_fingerprint, ports, read_deployment, clock):
    """Preflight exact protected full-mode selection, before registry/gate creation.

    No sign, publication, provider start or worker action is invoked here.
    The independently authenticated source/decision reader is required; absence
    or invalid protected configuration never falls back to the partial variant.
    """
    try:
        if (
            type(ports) is not ProtectedFullNativeControllerPorts
            or type(ports.package_read_ports) is not dict
            or not (
                (type(ports.provider_group) is NativeProviderObservationGroup and ports.provider_factory is None)
                or (ports.provider_group is None and type(ports.provider_factory) is ProtectedLinuxProviderFactory)
            )
            or any(
                not callable(getattr(ports, name))
                for name in (
                    'read_projection',
                    'read_role_mounts',
                    'read_installation',
                    'read_topology',
                    'read_context',
                    'sign_appointment',
                    'sign_witness',
                    'publish_evidence',
                    'publish_authority',
                )
            )
        ):
            raise _deny()
        package_ports = dict(ports.package_read_ports)
        intent = package_ports.get('intent')
        if type(intent) is not NativeInstallationIntent or package_ports.get('clock') is not clock:
            raise _deny()
        package_ports = bind_active_source_package_read_ports(package_ports)
        bound.require_current()
        if read_deployment() != deployment:
            raise _deny()
        policy_scope = qualify_native_policy_reader_scope(
            package_read_ports=package_ports, read_role_mounts=ports.read_role_mounts
        )
        expected = full_selection_record(deployment, policy_scope, clock=clock)
        active_generation = require_active_package_selection(package_ports)

        def selected(*, verify_deployment=True):
            bound.require_current()
            if (
                read_protected_full_selection(expected, clock=clock) != expected
                or require_active_package_selection(package_ports) != active_generation
                or (verify_deployment and read_deployment() != deployment)
            ):
                raise _deny()

        selected()
        reader_bound = bind_native_policy_reader(bound, policy_scope, clock=clock)

        def read_projection():
            reader_bound.require_current()
            value = ports.read_projection(reader_bound, request_fingerprint)
            reader_bound.require_current()
            return value

        preparation = qualify_full_native_preparation(
            bound=bound,
            expected_deployment=deployment,
            request_fingerprint=request_fingerprint,
            read_deployment=read_deployment,
            read_projection=read_projection,
            read_role_mounts=ports.read_role_mounts,
            package_read_ports=package_ports,
        )

        if (
            preparation.scope != policy_scope.scope
            or preparation.installation_fingerprint != policy_scope.installation_fingerprint
            or preparation.registry_fingerprint != policy_scope.registry_fingerprint
            or preparation.policy_generation != policy_scope.policy_generation
        ):
            raise _deny()

        def read_installation():
            # The protected read already checks exact installed selection. The
            # expensive Git/deployment resolution is repeated before the gate,
            # not for each witness publication callback during the attempt.
            selected(verify_deployment=False)
            return ports.read_installation()

        provider_group = ports.provider_group
        if ports.provider_factory is not None:
            provider_group = ports.provider_factory.build(
                expected_installation=preparation.installation_fingerprint,
                expected_registry=preparation.registry_fingerprint,
                read_installation=read_installation,
                clock=clock,
            )

        coordinator = NativeWitnessCoordinator(
            read_installation=read_installation,
            read_context=ports.read_context,
            sign_appointment=ports.sign_appointment,
            sign_witness=ports.sign_witness,
            publish_evidence=ports.publish_evidence,
            publish_authority=ports.publish_authority,
            clock=clock,
            provider_group=provider_group,
            read_topology=ports.read_topology,
            read_role_mounts=ports.read_role_mounts,
            full_preparation=preparation,
        )
        projection = read_projection()
        if coordinator.require_full_preparation(bound, request_fingerprint, projection) != preparation:
            raise _deny()
        selected()
        return coordinator
    except Exception:
        raise _deny() from None
