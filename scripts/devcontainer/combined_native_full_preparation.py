"""Read-only prequalification for a future protected full-native controller.

This intentionally has no CLI, HTTP or registered launch path. The protected
installation owner supplies independently authenticated *read* ports, not
browser flags, credentials, or caller-selected signing/observation commands.
A qualified preparation is not an attempt, authority, witness or result.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from app.bootstrap.combined_technical_request_operator import (
    CombinedRequestProjection,
    decode_projection,
    encode_projection,
)
from app.infrastructure_automation.remote_combined_dns_policy import read_protected_combined_dns_policy
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_technical_result_binding import technical_targets_fingerprint
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_installation_delivery import read_public_package
from scripts.devcontainer.combined_native_installation_package import (
    NativeInstallationPackage,
    valid_native_package_read_ports,
)
from scripts.devcontainer.combined_native_source_active_selection import require_active_package_selection
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope
from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan, decode_combined_plan
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_authority_principals import appointment_fingerprint, parse_appointment


@dataclass(frozen=True, slots=True, repr=False)
class QualifiedFullNativePreparation:
    deployment_fingerprint: str
    installation_fingerprint: str
    registry_fingerprint: str
    request_fingerprint: str
    acknowledgement_fingerprint: str
    target_fingerprint: str
    policy_generation: str
    provider_purposes: tuple[str, ...]
    scope: NativeWitnessScope
    original_projection: CombinedRequestProjection
    execution_authorized: bool = False
    mutation_authorized: bool = False
    full_preflight_verified: bool = False

    def require_projection(self, bound, request_fingerprint, projection, *, now):
        baseline = self.original_projection
        if (
            type(bound) is not BoundLedger
            or (bound.project, bound.cluster, bound.source, bound.image, bound.connection_id)
            != (self.scope.project, self.scope.cluster, self.scope.source, self.scope.image, self.scope.connection_id)
            or request_fingerprint != self.request_fingerprint
            or type(projection) is not CombinedRequestProjection
            or (projection.appointment, projection.project, projection.source, projection.target, projection.decision)
            != (baseline.appointment, baseline.project, baseline.source, baseline.target, baseline.decision)
            or not baseline.decision.acknowledged_at <= now < baseline.decision.expires_at
        ):
            raise _deny()
        if appointment_fingerprint(parse_appointment(bound.appointment)) != baseline.appointment:
            raise _deny()
        bound.require_current()

    def require_binding(self, binding, targets):
        """Recheck immutable scope after consume, without extending attempt time."""
        baseline = self.original_projection
        request = baseline.decision.request
        target = baseline.target
        if (
            type(binding) is not CombinedTechnicalResultBinding
            or targets != target.targets
            or (
                binding.job_public_id,
                binding.actor_id,
                binding.connection_id,
                binding.attempt_nonce,
                binding.source_review_fingerprint,
                binding.target_review_fingerprint,
                binding.host_registry_fingerprint,
                binding.host_access_fingerprint,
                binding.inventory_store_binding,
                binding.ee_digest,
                binding.targets_fingerprint,
            )
            != (
                request.job_public_id,
                request.actor_id,
                request.connection_id,
                request.attempt_nonce,
                baseline.source.fingerprint,
                target.context_fingerprint,
                target.context.host_registry_fingerprint,
                target.context.host_access_fingerprint,
                target.context.inventory_store_binding,
                target.execution_environment_digest,
                technical_targets_fingerprint(target.targets),
            )
        ):
            raise _deny()
        binding.statement()


def _deny():
    return AutomationPilotDenied('Protected full-native preparation unavailable or unqualified')


def qualify_full_native_preparation(
    *,
    bound,
    expected_deployment,
    request_fingerprint,
    read_deployment,
    read_projection,
    read_role_mounts,
    package_read_ports,
):
    """Require all four independently registered sources; never downgrade.

    The existing intentionally-partial controller is separate. If a protected
    full preparation is selected, absence, changed source, different mount
    generation or stale decision is refusal. The package reader validates
    the immutable read-only mount, approved intent, native pins and both
    signatures; the separate owner projection is revalidated against the
    existing request/decision wire. No registry issue, gate or worker is
    started here. A future launcher must recheck at dispatch, bind its actual
    provider ports and own every attempt's cleanup.
    """
    try:
        if (
            type(bound) is not BoundLedger
            or type(expected_deployment) is not CombinedDeploymentPlan
            or decode_combined_plan(expected_deployment.encode()) != expected_deployment
            or not _digest(request_fingerprint)
            or type(package_read_ports) is not dict
        ):
            raise _deny()
        # The allowed ports are read-only and fixed by the installation reader.
        if not valid_native_package_read_ports(package_read_ports):
            raise _deny()
        plan = expected_deployment.artifact
        appointment = parse_appointment(bound.appointment)
        if (bound.project, bound.connection_id, bound.source) != (plan.project, plan.connection_id, plan.source) or (
            appointment.project,
            appointment.cluster,
            appointment.connection_id,
            appointment.source_revision,
        ) != (bound.project, bound.cluster, bound.connection_id, bound.native_source):
            raise _deny()
        clock = package_read_ports['clock']

        def check_bound():
            bound.require_current()
            if read_deployment() != expected_deployment:
                raise _deny()

        def projection():
            value = read_projection()
            if (
                type(value) is not CombinedRequestProjection
                or value.appointment != appointment_fingerprint(appointment)
                or decode_projection(
                    encode_projection(value),
                    appointment,
                    {'request_fingerprint': request_fingerprint},
                    nonce=value.nonce,
                    now=clock(),
                )
                != value
            ):
                raise _deny()
            return value

        active_generation = require_active_package_selection(package_read_ports)

        def package():
            if require_active_package_selection(package_read_ports) != active_generation:
                raise _deny()
            value = read_public_package(**package_read_ports)
            if type(value) is not NativeInstallationPackage:
                raise _deny()
            return value

        check_bound()
        first = projection()
        installed = package()
        scope = installed.installation.scope
        target = first.target
        decision = first.decision
        if (
            (scope.project, scope.cluster, scope.source, scope.image, scope.connection_id)
            != (bound.project, bound.cluster, bound.source, bound.image, bound.connection_id)
            or scope.source_review_fingerprint != first.source.fingerprint
            or scope.ee_digest != target.execution_environment_digest
            or installed.registry.unavailable != ()
            or tuple(r.purpose for r in installed.registry.registrations) != tuple(sorted(PURPOSES))
            or len({r.source_fingerprint for r in installed.registry.registrations}) != len(PURPOSES)
            or not _digest(installed.topology.policy_generation)
            or target.context.dns_policy_ref != installed.topology.policy_generation
            or not {
                appointment.reviewer_key,
                appointment.observer_key,
                appointment.provenance_key,
                appointment.review_root,
                appointment.runtime_root,
            }
            <= set(installed.intent.excluded_keys)
            or decision.expires_at > min(installed.installation.expires_at, installed.registry.expires_at)
        ):
            raise _deny()

        def policy():
            return read_protected_combined_dns_policy(
                base_context=replace(target.context, dns_policy_ref=None, dns_requirements=()),
                targets=target.targets,
                scope_expires_at=target.expires_at,
                now=clock(),
                expected_root_public_key=dict(installed.installation.pins)['dns-policy'].public_key,
                expected_policy_fingerprint=installed.topology.policy_generation,
            )

        qualified_policy = policy()
        expected_roles = dict(installed.topology.roles)
        if (
            qualified_policy is None
            or qualified_policy.context != target.context
            or decision.expires_at > qualified_policy.expires_at
            or read_role_mounts() != expected_roles
        ):
            raise _deny()
        # Re-read every independent boundary, not the first cached value.
        # Owner transport uses a fresh nonce per read; compare its exact
        # stable payload/appointment rather than requiring nonce replay.
        check_bound()
        second = projection()
        if (
            (second.source, second.target, second.decision) != (first.source, first.target, first.decision)
            or package() != installed
            or policy() != qualified_policy
            or read_role_mounts() != expected_roles
            or not clock() < decision.expires_at
        ):
            raise _deny()
        check_bound()
        if require_active_package_selection(package_read_ports) != active_generation:
            raise _deny()
        return QualifiedFullNativePreparation(
            expected_deployment.fingerprint,
            installed.installation.fingerprint,
            installed.registry.fingerprint,
            request_fingerprint,
            decision.acknowledgement_fingerprint,
            target.context_fingerprint,
            installed.topology.policy_generation,
            tuple(sorted(PURPOSES)),
            scope,
            first,
        )
    except Exception:
        raise _deny() from None


def bind_full_native_readers(bound, preparation, request_fingerprint, *, clock):
    """Carry only the already qualified full public reader scope to owner jobs."""
    if (
        type(bound) is not BoundLedger
        or bound.full_native_preparation is not None
        or bound.native_policy_reader_scope is not None
        or type(preparation) is not QualifiedFullNativePreparation
    ):
        raise _deny()
    preparation.require_projection(bound, request_fingerprint, preparation.original_projection, now=clock())
    return replace(bound, full_native_preparation=preparation)


def full_native_reader_mounts(preparation, *, project, cluster, source, image, connection_id, operation):
    """Fixed least-privilege reader arguments for the independently qualified scope.

    This does not create or inspect the host filesystem. The actual launcher
    must maintain existing exact Docker readbacks. The signer and passive
    worker never receive these mounts, and the legacy partial path is separate.
    """
    from scripts.devcontainer.combined_native_witness_installer import native_witness_mounts

    if (
        type(preparation) is not QualifiedFullNativePreparation
        or preparation.execution_authorized is not False
        or preparation.mutation_authorized is not False
        or preparation.full_preflight_verified is not False
        or preparation.provider_purposes != tuple(sorted(PURPOSES))
        or (project, cluster, source, image, connection_id)
        != (
            preparation.scope.project,
            preparation.scope.cluster,
            preparation.scope.source,
            preparation.scope.image,
            preparation.scope.connection_id,
        )
        or not _digest(preparation.policy_generation)
    ):
        raise _deny()
    if operation in (
        'combined-request-prove',
        'combined-owner-prove',
        'combined-start-prove',
        'combined-post-prove',
        'combined-post-review',
    ):
        return ()
    if operation in ('combined-request-read', 'combined-owner-run', 'combined-start-run'):
        role = 'policy-reader'
    elif operation == 'combined-post-run':
        role = 'result-owner'
    else:
        raise _deny()
    return native_witness_mounts(project, role, policy_generation=preparation.policy_generation)
