"""Fixed, separate stock selector phases after an admitted package is installed.

The independent deployment owner must supply a current canonical operation
receipt. Package, active status and role topology stay qualified, with no
new key, request, ACK, network access, worker, or execution authorization.
"""

from hashlib import sha256

from app.infrastructure_automation.remote_combined_setup_status import parse_setup_status
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_full_selection_install import (
    install_full_selection,
    prepare_full_selection,
    read_protected_full_selection,
    selection_wire,
)
from scripts.devcontainer.combined_native_setup_launch import FULL_SELECTION_PHASES
from scripts.devcontainer.combined_native_setup_status_delivery import read_installed_setup_status
from scripts.devcontainer.combined_native_source_active_selection import require_active_package_selection
from scripts.devcontainer.combined_result_deployment import decode_combined_plan


def _deny():
    return AutomationPilotDenied('Stock full selection refused; preserve current state')


def run_stock_full_selection(
    phase,
    *,
    deployment_fingerprint,
    read_deployment_wire,
    package_read_ports,
    read_role_mounts,
    read_full_base_context=None,
    policy_generation=None,
):
    """Only a complete active package can create its narrowly bound selector."""
    try:
        if phase not in FULL_SELECTION_PHASES:
            raise _deny()
        clock = package_read_ports['clock']
        args = dict(package_read_ports=package_read_ports, read_role_mounts=read_role_mounts)
        raw = read_installed_setup_status(**args)
        recorded = parse_setup_status(raw)
        generation = require_active_package_selection(package_read_ports, status_wire=raw)
        if generation is None or recorded['unavailable'] or set(recorded['registered']) != set(PURPOSES):
            raise _deny()

        def read_deployment():
            # Independent host's bounded public read; no plan data is taken
            # from the request. Recheck the signed active generation as well.
            wire = read_deployment_wire()
            if type(wire) is not str or not 0 < len(wire) < 8192:
                raise _deny()
            raw_wire = bytes.fromhex(wire)
            if raw_wire.hex() != wire:
                raise _deny()
            plan = decode_combined_plan(raw_wire)
            if (
                plan.fingerprint != deployment_fingerprint
                or require_active_package_selection(package_read_ports, status_wire=raw) != generation
                or not clock() < package_read_ports['intent'].expires_at
            ):
                raise _deny()
            return plan

        deployment = read_deployment()
        phase_args = dict(expected_deployment=deployment, read_deployment=read_deployment, **args)

        def selected():
            value = prepare_full_selection(**phase_args)
            if (
                value.installation_intent_fingerprint != recorded['intent_fingerprint']
                or value.public_package_fingerprint != recorded['package_fingerprint']
                or value.installation_fingerprint != recorded['installation_fingerprint']
                or value.registry_fingerprint != recorded['registry_fingerprint']
                or value.policy_generation != recorded['policy_generation']
            ):
                raise _deny()
            return value

        initial = selected()
        extra = {}
        if phase == 'read-full-attachment':
            from dataclasses import asdict

            from scripts.devcontainer.combined_native_policy_review_install import qualify_native_policy_reader_scope
            from scripts.devcontainer.combined_native_workspace_attachment import prepare_native_workspace_attachment
            from scripts.devcontainer.native_full_base_context import derive_full_target

            if initial.policy_generation != policy_generation or not callable(read_full_base_context):
                raise _deny()

            def read_target():
                policy_scope = qualify_native_policy_reader_scope(**args)
                value = read_full_base_context()
                if policy_scope.policy_generation != initial.policy_generation:
                    raise _deny()
                return derive_full_target(value, policy_scope=policy_scope, clock=clock)

            attachment = prepare_native_workspace_attachment(read_target=read_target, **phase_args)
            if attachment.mode != 'full_preparation':
                raise _deny()
            extra['attachment'] = asdict(attachment)
            state = 'attachment_prepared'
        elif phase == 'prepare-full-selection':
            state = 'selection_prepared'
        elif phase == 'publish-full-selection':
            state = install_full_selection(**phase_args)
        else:
            if read_protected_full_selection(initial, clock=clock) != initial:
                raise _deny()
            state = 'selection_recorded'
        if (
            selected() != initial
            or read_installed_setup_status(**args) != raw
            or read_deployment() != deployment
            or not clock() < initial.expires_at
        ):
            raise _deny()
        return dict(
            state=state,
            registered_count=4,
            unavailable_count=0,
            selection_fingerprint=sha256(selection_wire(initial)).hexdigest(),
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
            **extra,
        )
    except Exception:
        raise _deny() from None
