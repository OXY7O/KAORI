"""One installer-derived public workspace attachment plan, never applied here.

Partial source setup exposes only redacted status. Full installation requires
the exact selected signed package, actual protected selector and current
provider-owned DNS policy; failure cannot silently downgrade to partial.
Controller setup receives private public-read mounts separately from the web.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from app.infrastructure_automation.remote_combined_dns_policy import read_protected_combined_dns_policy
from app.infrastructure_automation.remote_combined_setup_status import parse_setup_status
from app.infrastructure_automation.remote_combined_technical_context import CombinedTechnicalContextSnapshot
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    combined_technical_source_fingerprint,
)
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_full_selection_install import (
    full_selection_mount,
    full_selection_record,
    read_protected_full_selection,
)
from scripts.devcontainer.combined_native_installation_delivery import package_mount, read_public_package
from scripts.devcontainer.combined_native_policy_review_install import (
    native_policy_workspace_fragment,
    qualify_native_policy_reader_scope,
)
from scripts.devcontainer.combined_native_setup_status_delivery import (
    read_installed_setup_status,
    setup_status_workspace_fragment,
)
from scripts.devcontainer.combined_native_source_active_selection import (
    active_catalog_reader_mounts,
    require_active_package_selection,
)


@dataclass(frozen=True, slots=True, repr=False)
class NativeWorkspaceAttachment:
    mode: str
    workspace_fragment: dict
    controller_public_mounts: tuple[str, ...]
    execution_authorized: bool = False
    mutation_authorized: bool = False
    full_preflight_verified: bool = False


def _deny():
    return AutomationPilotDenied('Protected native workspace attachment unavailable or unqualified')


def prepare_native_workspace_attachment(
    *, expected_deployment, read_deployment, read_target, package_read_ports, read_role_mounts
):
    """Qualify existing installer outputs and produce fixed mount arguments.

    No browser metadata, source choice, signer, credential, approval, worker,
    Compose apply or actual installation occurs here. The current target is
    independently resolved from existing canonical owner context, not a form.
    """
    try:
        args = dict(package_read_ports=package_read_ports, read_role_mounts=read_role_mounts)
        raw = read_installed_setup_status(**args)
        recorded = parse_setup_status(raw)
        active_generation = require_active_package_selection(package_read_ports, status_wire=raw)
        fragment = setup_status_workspace_fragment(**args)
        if set(fragment['services']) != {'workspace'} or len(fragment['services']['workspace']['volumes']) != 1:
            raise _deny()
        if set(recorded['registered']) != set(PURPOSES):
            # Only explicitly recorded missing sources may yield setup-only.
            # A selected full configuration error is not classified as partial.
            if (
                not recorded['unavailable']
                or read_installed_setup_status(**args) != raw
                or require_active_package_selection(package_read_ports, status_wire=raw) != active_generation
            ):
                raise _deny()
            return NativeWorkspaceAttachment('setup_required', fragment, ())
        if recorded['unavailable']:
            raise _deny()

        def current_policy():
            return qualify_native_policy_reader_scope(**args)

        policy = current_policy()
        clock = package_read_ports['clock']
        if (
            read_deployment() != expected_deployment
            or policy.intent_fingerprint != recorded['intent_fingerprint']
            or policy.package_fingerprint != recorded['package_fingerprint']
            or policy.installation_fingerprint != recorded['installation_fingerprint']
            or policy.registry_fingerprint != recorded['registry_fingerprint']
            or policy.policy_generation != recorded['policy_generation']
        ):
            raise _deny()
        selection = full_selection_record(expected_deployment, policy, clock=clock)
        if read_protected_full_selection(selection, clock=clock) != selection:
            raise _deny()
        target = read_target()
        if (
            type(target) is not CombinedTechnicalContextSnapshot
            or target.execution_authorized is not False
            or target.mutation_authorized is not False
            or target.context.connection_id != policy.scope.connection_id
            or target.source_revision != TECHNICAL_CANDIDATE_SHA
            or policy.scope.source_review_fingerprint != combined_technical_source_fingerprint()
            or target.execution_environment_digest != policy.scope.ee_digest
            or target.context.dns_policy_ref != policy.policy_generation
            or target.context.fingerprint(target.targets) != target.context_fingerprint
            or not clock() < target.expires_at
        ):
            raise _deny()

        def policy_readback():
            evidence = read_protected_combined_dns_policy(
                base_context=replace(target.context, dns_policy_ref=None, dns_requirements=()),
                targets=target.targets,
                scope_expires_at=target.expires_at,
                now=clock(),
                expected_root_public_key=policy.root_public_key,
                expected_policy_fingerprint=policy.policy_generation,
            )
            if evidence is None or evidence.context != target.context:
                raise _deny()
            return evidence

        evidence = policy_readback()
        policy_fragment = native_policy_workspace_fragment(policy, read_current=current_policy, clock=clock)
        if set(policy_fragment['services']) != {'workspace'} or fragment['volumes'] != policy_fragment['volumes']:
            raise _deny()
        mounts = fragment['services']['workspace']['volumes'] + policy_fragment['services']['workspace']['volumes']
        if (
            len(mounts) != 2
            or {m['target'] for m in mounts}
            != {'/run/kaori/combined-native-setup-status', '/run/kaori/combined-provider-dns-policy'}
            or any(m['read_only'] is not True for m in mounts)
        ):
            raise _deny()
        installed = read_public_package(**package_read_ports)
        if (
            installed.intent.fingerprint != policy.intent_fingerprint
            or installed.installation.fingerprint != policy.installation_fingerprint
            or installed.registry.fingerprint != policy.registry_fingerprint
            or read_role_mounts() != dict(installed.topology.roles)
        ):
            raise _deny()
        intent = installed.intent
        controller_mounts = (
            package_mount(intent, 'reader'),
            full_selection_mount(intent, 'reader'),
            *dict(installed.topology.roles)['coordinator'],
            *(active_catalog_reader_mounts(active_generation) if active_generation is not None else ()),
        )
        if not all('readonly' in m.split(',') for m in controller_mounts) or len(
            {v.split('=', 1)[1] for m in controller_mounts for v in m.split(',') if v.startswith('target=')}
        ) != len(controller_mounts):
            raise _deny()
        if (
            read_target() != target
            or policy_readback() != evidence
            or read_protected_full_selection(selection, clock=clock) != selection
            or current_policy() != policy
            or read_deployment() != expected_deployment
            or read_installed_setup_status(**args) != raw
            or require_active_package_selection(package_read_ports, status_wire=raw) != active_generation
        ):
            raise _deny()
        return NativeWorkspaceAttachment(
            'full_preparation',
            {'services': {'workspace': {'volumes': mounts}}, 'volumes': fragment['volumes']},
            controller_mounts,
        )
    except Exception:
        raise _deny() from None
