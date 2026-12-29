"""Private Development-only combined read-only result launcher.

The deployment owner must supply separately admitted immutable combined
tooling evidence. A facts-v1 receipt does not authorize this operation.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.infrastructure_automation.remote_combined_technical_lifecycle import CombinedLaunchReservation
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.security.authority_files import read_authority_file
from scripts.devcontainer.combined_completed_review_archive_role import invoke_archive_review, prepare_archive_directory
from scripts.devcontainer.combined_native_full_controller_ports import (
    ProtectedFullNativeControllerPorts,
    prepare_protected_full_coordinator,
)
from scripts.devcontainer.combined_native_full_preparation import bind_full_native_readers
from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan, decode_combined_plan
from scripts.devcontainer.result_controller_binding import _qualify_binding
from scripts.devcontainer.result_live_launcher import (
    broker_pin,
    exact_gate_binding,
    qualify_artifacts,
)
from scripts.devcontainer.worker_authority_ledger_launcher import prepare_ledger_binding
from scripts.devcontainer.worker_combined_technical_material_transport import read_broker_public_pin
from scripts.devcontainer.worker_combined_technical_native_parent import PreparedCombinedSupervisor
from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins
from scripts.devcontainer.worker_combined_technical_parent import CombinedParentOutcome
from scripts.devcontainer.worker_combined_technical_registry_role import PreparedCombinedRegistry
from scripts.devcontainer.worker_result_network import ResultNetworkGate

_PLAN_DIR = Path('/run/kaori/combined-deployment')


def _deny():
    return ValueError('Protected combined result controller refused')


def read_combined_admitted_plan(project, connection_id):
    from scripts.devcontainer.portable_docker import ROOT

    path = _PLAN_DIR / 'combined-deployment.json'
    if not path.is_file() or path.is_symlink() or not os.statvfs(path).f_flag & os.ST_RDONLY:
        raise _deny()
    candidate = decode_combined_plan(read_authority_file(_PLAN_DIR, path.name))
    artifact = candidate.artifact
    if (artifact.project, artifact.connection_id) != (project, connection_id) or os.environ.get(
        'KAORI_COMBINED_RESULT_DEPLOYMENT_CONFIRMATION'
    ) != candidate.fingerprint:
        raise _deny()

    def git(*args):
        return subprocess.check_output(['git', '-C', str(ROOT), *args], timeout=15).decode().strip()

    if git('rev-parse', 'HEAD') != artifact.source or git('status', '--porcelain', '--untracked-files=all'):
        raise _deny()
    return candidate


def run_combined_controller(project, connection_id, request_fingerprint, *, clock=lambda: datetime.now(UTC)):
    """One private exact request, not a registered live entry point.

    The prepared owner re-reads the exact current request/ACK before consume.
    No source, signer, host, gate, or generic command is accepted from UI.
    """
    return _run_combined_controller(project, connection_id, request_fingerprint, clock=clock)


def run_protected_full_combined_controller(
    project, connection_id, request_fingerprint, *, installed_ports, clock=lambda: datetime.now(UTC)
):
    """Private owner composition only, never registered in the partial CLI.

    Exact independently selected installation and provider ports must exist.
    This remains a read-only combined attempt; it never reports Apply,
    execution admission, or Full Preflight from process exit alone.
    """
    if type(installed_ports) is not ProtectedFullNativeControllerPorts:
        return CombinedParentOutcome('refused', 'full-native-preparation')
    return _run_combined_controller(
        project, connection_id, request_fingerprint, clock=clock, full_ports=installed_ports
    )


def _run_combined_controller(project, connection_id, request_fingerprint, *, clock, full_ports=None):
    stage = 'deployment'
    outcome = CombinedParentOutcome('refused', stage)
    bound = registry = gate = supervisor = None
    gate_attempted = gate_entered = False
    clean = True
    try:
        if type(project) is not str or type(connection_id) is not int or not _digest(request_fingerprint):
            raise _deny()
        candidate = read_combined_admitted_plan(project, connection_id)
        if type(candidate) is not CombinedDeploymentPlan:
            raise _deny()
        plan = candidate.artifact
        stage = 'binding'
        bound = prepare_ledger_binding(project, connection_id, persistent_scope=True, native_identity=True)
        if (bound.project, bound.connection_id, bound.source) != (plan.project, plan.connection_id, plan.source):
            raise _deny()
        controller = _qualify_binding(project, bound)
        qualify_artifacts(plan, controller.transport)
        pin = broker_pin(project, plan.source)
        if read_broker_public_pin() != pin or not controller.current():
            raise _deny()

        def read_pins():
            return read_native_owner_pins(controller.appointment, bound.image)

        def read_pin():
            value = read_broker_public_pin()
            return value if value == pin else None

        coordinator = None
        if full_ports is not None:
            stage = 'full-native-preparation'
            coordinator = prepare_protected_full_coordinator(
                bound=bound,
                deployment=candidate,
                request_fingerprint=request_fingerprint,
                ports=full_ports,
                read_deployment=lambda: read_combined_admitted_plan(project, connection_id),
                clock=clock,
            )
            if coordinator is None or not controller.current() or read_pin() is None:
                raise _deny()
            bound = bind_full_native_readers(bound, coordinator.full_preparation, request_fingerprint, clock=clock)
            stage = 'archive-storage'
            prepare_archive_directory(bound)
        # Existing exact provider/network and pinned gate qualification.
        identity = exact_gate_binding(plan)
        reservation = CombinedLaunchReservation(str(uuid4()), identity.launch_nonce)
        stage = 'registry-preparation'
        registry = PreparedCombinedRegistry(bound, reservation, request_fingerprint, clock=clock)
        registry.prepare_public(clock() + timedelta(seconds=90))
        stage = 'closed-gate'
        gate = ResultNetworkGate(identity)
        gate_attempted = True
        gate.__enter__()
        gate_entered = True
        stage = 'supervisor-preparation'
        supervisor = PreparedCombinedSupervisor(
            bound,
            reservation,
            gate,
            request_fingerprint,
            registry,
            read_pins=read_pins,
            read_broker_pin=read_pin,
            clock=clock,
            **({'witness_coordinator': coordinator} if coordinator is not None else {}),
        )
        supervisor.prepare()
        stage = 'supervisor-attempt'
        outcome = supervisor.execute()
        if (
            type(outcome) is not CombinedParentOutcome
            or outcome.execution_authorized is not False
            or outcome.full_preflight_verified is not False
            or (
                outcome.status == 'partial_recorded'
                and (outcome.local_removed is not True or not _digest(outcome.result_fingerprint))
            )
        ):
            outcome = CombinedParentOutcome('reconciliation_required', stage)
        if (
            coordinator is not None
            and outcome.status == 'partial_recorded'
            and supervisor.closed
            and supervisor.cleanup_verified is True
        ):
            # Only after exact committed result and cleanup; historical archive
            # is outside the attempt budget. Never change a committed partial
            # into a failure or repeat collection because archiving is pending.
            archive_stage = 'review-archive-pending'
            try:
                archive = invoke_archive_review(bound, supervisor.review_capture, read_pins=read_pins, clock=clock)
                if archive.status == 'recorded':
                    archive_stage = 'review-archive-recorded'
            except Exception:
                pass
            outcome = replace(outcome, stage=archive_stage)
    except Exception:
        outcome = CombinedParentOutcome(
            'reconciliation_required' if stage == 'supervisor-attempt' else 'refused', stage
        )
    finally:
        if supervisor is not None:
            # The supervisor owns gate and all roles after construction.
            # Never retry a cleanup whose exact readback is uncertain.
            try:
                clean = supervisor.cleanup_verified is True if supervisor.closed else supervisor.close() is True
            except Exception:
                clean = False
        else:
            if gate_attempted:
                if gate_entered:
                    try:
                        gate.close()
                        clean = gate.identifier is None
                    except Exception:
                        clean = False
                else:
                    clean = False
            if registry is not None:
                try:
                    clean = registry.close(clock() + timedelta(seconds=45)) is True and clean
                except Exception:
                    clean = False
        if bound is not None:
            try:
                clean = bound.close() is True and clean
            except Exception:
                clean = False
    if not clean:
        return CombinedParentOutcome(
            'reconciliation_required', 'controller-cleanup', outcome.local_removed, outcome.result_fingerprint
        )
    return outcome


def cli(argv):
    """Strict Development diagnostic entrypoint, never the legacy facts path."""
    try:
        from scripts.devcontainer.result_live_launcher import PROJECT

        if (
            len(argv) != 3
            or PROJECT.fullmatch(argv[0]) is None
            or re.fullmatch(r'[1-9][0-9]{0,8}', argv[1]) is None
            or not _digest(argv[2])
        ):
            raise _deny()
        outcome = run_combined_controller(argv[0], int(argv[1]), argv[2])
        if (
            type(outcome) is not CombinedParentOutcome
            or outcome.status not in ('partial_recorded', 'refused', 'reconciliation_required', 'incomplete')
            or outcome.execution_authorized is not False
            or outcome.full_preflight_verified is not False
        ):
            raise _deny()
        success = (
            outcome.status == 'partial_recorded'
            and outcome.local_removed is True
            and _digest(outcome.result_fingerprint)
        )
        print(
            'COMBINED_PARTIAL_OUTCOME='
            + (
                'partial_recorded'
                if success
                else 'reconciliation_required'
                if outcome.status == 'partial_recorded'
                else outcome.status
            ),
            flush=True,
        )
        return 0 if success else 1
    except (Exception, KeyboardInterrupt):
        print('COMBINED_PARTIAL_OUTCOME=refused', flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(cli(sys.argv[1:]))
