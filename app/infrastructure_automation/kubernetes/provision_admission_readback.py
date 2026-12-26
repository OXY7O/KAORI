"""Read current Kubespray Apply admission evidence without authorizing a launch."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.kubernetes import verification
from app.infrastructure_automation.kubernetes.committed_preflight import (
    _HOST_PREFLIGHT_OPERATION,
    _committed_host_evidence,
    matches_committed_host_inventory,
)
from app.infrastructure_automation.kubernetes.inventory_document import network_intent_fingerprint
from app.infrastructure_automation.kubernetes.plan_approval import review_current_plan_acknowledgement
from app.infrastructure_automation.kubernetes.provision_access_binding import (
    ProvisionAccessBinding,
    _resolve_locked_plan_access_members,
)
from app.infrastructure_automation.kubernetes.provision_inventory import _render_provision_inventory
from app.infrastructure_automation.kubernetes.provision_launch_authority import (
    VerifiedProvisionGrant,
    read_verified_provision_grant,
)
from app.infrastructure_automation.kubernetes.provision_launch_binding import (
    ProvisionLaunchBinding,
    _well_formed,
    matches_provision_launch_grant,
)
from app.infrastructure_automation.kubernetes.provision_launch_claim import _observe_committed_provision_claim
from app.infrastructure_automation.kubernetes.provision_launch_coordinator import (
    CommittedProvisionEvidence,
    _current_provision_launch_binding,
)
from app.infrastructure_automation.kubernetes.provision_runner_inputs import (
    StagedProvisionRunnerInputs,
    stage_provision_runner_inputs,
)
from app.infrastructure_automation.kubernetes.provision_runtime_authority import (
    ProvisionRuntimeMeasurement,
    read_provision_runtime_measurement,
)
from app.infrastructure_automation.kubernetes.provision_runtime_guard import _utc_now
from app.infrastructure_automation.kubernetes.provision_source import ProvisionSourceCandidate
from app.infrastructure_automation.kubernetes.provision_worker_prepare import PreparedProvisionWorker
from app.infrastructure_automation.kubernetes.run_reservation import (
    TargetReservationDenied,
    _plan_targets,
    _resource_keys,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.automation import AutomationInventoryAssignment
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint

_HEX = re.compile(r'[a-f0-9]{64}')


@dataclass(frozen=True, slots=True, repr=False)
class ProvisionAdmissionReadback:
    fingerprint: str
    expires_at: datetime
    credentials_authorized: Literal[False] = field(default=False, init=False)
    execution_authorized: Literal[False] = field(default=False, init=False)


def read_preregistration_claim_scope(
    evidence: CommittedProvisionEvidence, *, task_id: str
) -> tuple[str, str, str] | None:
    """Read exact current Run metadata for the internal identity verifier.

    The caller must separately rederive the binding and qualify runtime, API
    identity and access. This does not start or consume an Apply or permit I/O.
    """
    if type(evidence) is not CommittedProvisionEvidence or evidence.execution_authorized is not False:
        return None
    try:
        if not _observe_committed_provision_claim(
            claim=evidence.claim,
            current=evidence.binding,
            task_id=task_id,
            expected_grant=evidence.grant,
        ):
            return None
    except SQLAlchemyError:
        return None
    return evidence.binding.plan_fingerprint, evidence.binding.run_public_id, evidence.claim.fingerprint


def read_claim_bound_api_identity(
    evidence: CommittedProvisionEvidence,
    *,
    task_id: str,
    statement: bytes,
    signature: bytes,
    verification_key: Ed25519PublicKey,
    independently_resolved_identity: dict[str, str],
) -> str | None:
    """Correlate offline evidence, never select a signer or authorize provider I/O.

    The internal caller must qualify the signer and identity from independent
    authorities, rederive the Run binding, and enforce freshness at use.
    """
    if type(independently_resolved_identity) is not dict:
        return None
    identity = independently_resolved_identity.copy()
    if set(identity) != {'runtime', 'origin', 'ca', 'namespace', 'credential'}:
        return None
    first = read_preregistration_claim_scope(evidence, task_id=task_id)
    if first is None:
        return None
    plan, run, claim = first
    receipt = verification.verify_preregistration_identity(
        statement,
        signature=signature,
        verification_key=verification_key,
        current={**identity, 'plan': plan, 'run': run, 'claim': claim},
        now=datetime.now(UTC),
    )
    if receipt is None or read_preregistration_claim_scope(evidence, task_id=task_id) != first:
        return None
    return receipt


def _live(expiry: datetime, now: datetime) -> bool:
    return type(expiry) is datetime and expiry.tzinfo is UTC and now < expiry


def _qualifies(runtime: object, access: object, now: datetime) -> bool:
    return (
        type(runtime) is ProvisionRuntimeMeasurement
        and type(access) is ProvisionAccessBinding
        and runtime.credentials_authorized is False
        and runtime.execution_authorized is False
        and access.credentials_authorized is False
        and access.execution_authorized is False
        and type(runtime.fingerprint) is str
        and _HEX.fullmatch(runtime.fingerprint) is not None
        and type(access.fingerprint) is str
        and _HEX.fullmatch(access.fingerprint) is not None
        and _live(runtime.expires_at, now)
        and _live(access.expires_at, now)
    )


def _read_access_in_transaction(
    read_access: Callable[[ProvisionLaunchBinding, datetime], ProvisionAccessBinding | None],
    binding: ProvisionLaunchBinding,
    now: datetime,
) -> ProvisionAccessBinding | None:
    """Keep evidence locks local to one observation and leave no writes."""
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        return None
    transaction = session.begin()
    try:
        observed = read_access(binding, now)
        if session.get_transaction() is not transaction or session.new or session.dirty or session.deleted:
            return None
        return observed
    finally:
        if session.in_transaction():
            session.rollback()


def read_current_provision_admission(
    prepared: PreparedProvisionWorker,
    *,
    read_access: Callable[[ProvisionLaunchBinding, datetime], ProvisionAccessBinding | None],
) -> ProvisionAdmissionReadback | None:
    """Re-observe both proofs around the committed claim without sharing a transaction.

    The internal access callback resolves canonical locked records and must not
    commit or close the observation transaction. Locks do not survive either
    observation. Agreement is not a permit, a credential read, or a launch.
    """
    if (
        type(prepared) is not PreparedProvisionWorker
        or prepared.credentials_authorized is not False
        or prepared.execution_authorized is not False
    ):
        return None
    try:
        evidence = prepared.evidence
        claim, grant, binding = evidence.claim, evidence.grant, evidence.binding
        if (
            evidence.execution_authorized is not False
            or claim.run_public_id != binding.run_public_id
            or grant.grant.binding != binding
            or prepared.cancel() is not False
        ):
            return None
        initial = _utc_now()
        runtime = read_provision_runtime_measurement(claim=claim, grant=grant, now=initial)
        access = _read_access_in_transaction(read_access, binding, initial)
        if not _qualifies(runtime, access, initial) or prepared.cancel() is not False:
            return None
        if runtime is None or access is None:
            return None
        current = _utc_now()
        if current < initial:
            return None
        runtime_check = read_provision_runtime_measurement(claim=claim, grant=grant, now=current)
        access_check = _read_access_in_transaction(read_access, binding, current)
        if runtime_check != runtime or access_check != access or prepared.cancel() is not False:
            return None
        final = _utc_now()
        expires = min(runtime.expires_at, access.expires_at, grant.grant.expires_at)
        if final < current or not _live(expires, final):
            return None
        material: dict[str, object] = {
            'schema': 'kaori.kubespray.provision_admission_readback.v1',
            'run': binding.run_public_id,
            'claim': claim.fingerprint,
            'grant': grant.fingerprint,
            'runtime': runtime.fingerprint,
            'access': access.fingerprint,
            'expires_at': expires.isoformat(),
        }
        return ProvisionAdmissionReadback(sha256(canonical_statement(material)).hexdigest(), expires)
    except (AutomationPilotDenied, SQLAlchemyError, OSError, TypeError, ValueError, RuntimeError):
        return None


def _read_current_plan_access_from_locked_transaction(
    *,
    expected_grant: VerifiedProvisionGrant,
    task_id: str,
    provision_source: ProvisionSourceCandidate,
    now: datetime,
    read_locked: Callable[..., ProvisionAccessBinding | None],
) -> ProvisionAccessBinding | None:
    """Requalify a current Plan and independent grant around offline access metadata.

    The internal caller owns the transaction. The callback may only inspect
    canonical records under its locks. This is not a credential or launch permit.
    """
    if type(expected_grant) is not VerifiedProvisionGrant or type(now) is not datetime or now.tzinfo is not UTC:
        return None
    binding = expected_grant.grant.binding
    if not matches_provision_launch_grant(expected_grant.grant, current=binding, now=now):
        return None
    current = _current_provision_launch_binding(
        run_public_id=binding.run_public_id,
        task_id=task_id,
        worker_fingerprint=binding.worker_fingerprint,
        provision_source=provision_source,
    )
    if current != (binding, expected_grant.grant.approved_by):
        return None
    initial = _utc_now()
    if initial < now or read_verified_provision_grant(current=binding, now=initial) != expected_grant:
        return None
    observed = read_locked(binding=binding, now=initial, grant_expires_at=expected_grant.grant.expires_at)
    final = _utc_now()
    if (
        type(observed) is not ProvisionAccessBinding
        or observed.credentials_authorized is not False
        or observed.execution_authorized is not False
        or final < initial
        or not _live(observed.expires_at, final)
        or observed.expires_at > expected_grant.grant.expires_at
        or read_verified_provision_grant(current=binding, now=final) != expected_grant
    ):
        return None
    return observed


def _read_locked_connection_and_assignments(
    connection_id: int,
) -> tuple[IntegrationInstance, list[AutomationInventoryAssignment]] | None:
    session = db.session()
    if not session.in_transaction() or session.new or session.dirty or session.deleted:
        return None
    connection = session.get(IntegrationInstance, connection_id, with_for_update=True, populate_existing=True)
    if connection is None:
        return None
    assignments = list(
        session.execute(
            select(AutomationInventoryAssignment)
            .where(
                AutomationInventoryAssignment.integration_instance_id == connection_id,
                AutomationInventoryAssignment.enabled.is_(True),
            )
            .order_by(AutomationInventoryAssignment.host_id)
            .limit(4)
            .with_for_update(of=AutomationInventoryAssignment)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    if len(assignments) != 3:
        return None
    return connection, assignments


def _read_locked_plan_cohort(
    *, binding: ProvisionLaunchBinding, now: datetime
) -> tuple[JobExecution, IntegrationInstance, list[AutomationInventoryAssignment], str] | None:
    if not _well_formed(binding) or type(now) is not datetime or now.tzinfo is not UTC:
        return None
    try:
        approval = review_current_plan_acknowledgement(
            connection_id=binding.connection_id, plan_fingerprint=binding.plan_fingerprint, now=now
        )
        if approval is None:
            return None
        expected = approval.get('host_access_fingerprint')
        if type(expected) is not str or _HEX.fullmatch(expected) is None:
            return None
        plan, resource_keys = _plan_targets(binding.connection_id, approval)
        if (
            plan.public_id != binding.plan_public_id
            or payload_fingerprint(
                {
                    'active_resource_keys': list(resource_keys),
                    'plan_acknowledgement_fingerprint': payload_fingerprint(approval),
                }
            )
            != binding.targets_fingerprint
        ):
            return None
        locked = _read_locked_connection_and_assignments(binding.connection_id)
        if locked is None:
            return None
        connection, assignments = locked
        if _resource_keys(binding.connection_id, assignments) != resource_keys:
            return None
        return plan, connection, assignments, expected
    except (AutomationPilotDenied, TargetReservationDenied, SQLAlchemyError):
        return None


def _read_canonical_locked_plan_access(
    *, binding: ProvisionLaunchBinding, now: datetime, grant_expires_at: datetime
) -> ProvisionAccessBinding | None:
    """Read offline access only for the exact current Plan, never permit execution."""
    if type(now) is not datetime or now.tzinfo is not UTC or not _live(grant_expires_at, now):
        return None
    cohort = _read_locked_plan_cohort(binding=binding, now=now)
    if cohort is None:
        return None
    _, connection, assignments, expected = cohort
    try:
        return _resolve_locked_plan_access_members(
            binding=binding,
            connection=connection,
            assignments=assignments,
            expected_host_access_fingerprint=expected,
            now=now,
            grant_expires_at=grant_expires_at,
        )
    except (AutomationPilotDenied, TargetReservationDenied, SQLAlchemyError):
        return None


@dataclass(frozen=True, slots=True, repr=False)
class _ProvisionPlanInventory:
    targets: tuple[RemoteFactsTarget, ...]
    nodes: tuple[verification.ExpectedPilotNode, ...]
    pod_cidr: str
    service_cidr: str
    execution_authorized: Literal[False] = field(default=False, init=False)


def _project_locked_provision_inventory(
    assignments: list[AutomationInventoryAssignment], summary: dict, facts: dict
) -> _ProvisionPlanInventory | None:
    pod, service = facts.get('pod_cidr'), facts.get('service_cidr')
    if type(pod) is not str or type(service) is not str or len(assignments) != 3:
        return None
    try:
        if network_intent_fingerprint(pod, service) != summary.get('network_intent_fingerprint'):
            return None
        if any(
            type(row.id) is not int or row.id <= 0 or row.host is None or row.host.id != row.host_id
            for row in assignments
        ):
            return None
        ordered = sorted(assignments, key=lambda row: row.id)
        targets = tuple(RemoteFactsTarget(f'kaori-{row.id}', row.host_id, row.role) for row in ordered)
        nodes = tuple(
            verification.ExpectedPilotNode(row.host.id, row.host.name, row.host.address, row.role) for row in ordered
        )
        _render_provision_inventory(targets=targets, nodes=nodes, pod_cidr=pod, service_cidr=service)
        return _ProvisionPlanInventory(targets, nodes, pod, service)
    except (AutomationPilotDenied, ValueError, TypeError):
        return None


def _read_bound_plan_inventory(binding: ProvisionLaunchBinding, *, now: datetime) -> _ProvisionPlanInventory | None:
    cohort = _read_locked_plan_cohort(binding=binding, now=now)
    if cohort is None:
        return None
    plan, connection, assignments, _ = cohort
    summary = plan.result_summary_json
    if not isinstance(summary, dict) or summary.get('plan_fingerprint') != binding.plan_fingerprint:
        return None
    latest = db.session.execute(
        select(JobExecution)
        .where(
            JobExecution.integration_instance_id == connection.id,
            JobExecution.operation == _HOST_PREFLIGHT_OPERATION,
        )
        .order_by(JobExecution.created_at.desc(), JobExecution.id.desc())
        .limit(1)
        .with_for_update(of=JobExecution)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if latest is None or latest.public_id != summary.get('host_preflight_job_public_id'):
        return None
    facts, job_public_id = _committed_host_evidence(connection, [latest], now=now)
    if job_public_id != latest.public_id or not matches_committed_host_inventory(connection, assignments, facts):
        return None
    return _project_locked_provision_inventory(assignments, summary, facts)


@contextmanager
def stage_current_provision_plan_inputs(prepared: PreparedProvisionWorker) -> Iterator[StagedProvisionRunnerInputs]:
    """Build inert Runner files from database-bound Plan data, not broker-provided targets.

    The approved worker still owns independent admission, typed credential
    custody and process isolation. This stages no Job and opens no transport.
    """
    denied = 'Kubespray committed Plan inventory is unavailable or changed'
    if (
        type(prepared) is not PreparedProvisionWorker
        or prepared.execution_authorized is not False
        or prepared.credentials_authorized is not False
        or prepared.evidence.execution_authorized is not False
        or prepared.cancel() is not False
    ):
        raise AutomationPilotDenied(denied)
    binding = prepared.evidence.binding
    session = db.session()
    if (
        session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or session.get_bind().dialect.name != 'postgresql'
    ):
        raise AutomationPilotDenied(denied)
    try:
        with session.begin():
            session.execute(text("SET LOCAL lock_timeout = '1s'"))
            session.execute(text("SET LOCAL statement_timeout = '2s'"))
            if session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed':
                raise AutomationPilotDenied(denied)
            inventory = _read_bound_plan_inventory(binding, now=_utc_now())
    except SQLAlchemyError:
        raise AutomationPilotDenied(denied) from None
    if inventory is None or prepared.cancel() is not False:
        raise AutomationPilotDenied(denied)
    with stage_provision_runner_inputs(
        snapshot=prepared.snapshot,
        targets=inventory.targets,
        nodes=inventory.nodes,
        pod_cidr=inventory.pod_cidr,
        service_cidr=inventory.service_cidr,
    ) as staged:
        if prepared.cancel() is not False:
            raise AutomationPilotDenied(denied)
        yield staged


def _read_canonical_provision_admission(
    prepared: PreparedProvisionWorker, *, task_id: str, provision_source: ProvisionSourceCandidate
) -> ProvisionAdmissionReadback | None:
    """Use the canonical offline Plan reader; no caller-selected metadata callback."""
    if (
        type(prepared) is not PreparedProvisionWorker
        or prepared.credentials_authorized is not False
        or prepared.execution_authorized is not False
        or prepared.evidence.execution_authorized is not False
        or type(task_id) is not str
        or not 1 <= len(task_id) <= 64
    ):
        return None
    evidence = prepared.evidence
    if evidence.grant.grant.binding != evidence.binding:
        return None

    def read_access(current: ProvisionLaunchBinding, now: datetime) -> ProvisionAccessBinding | None:
        if current != evidence.binding:
            return None
        return _read_current_plan_access_from_locked_transaction(
            expected_grant=evidence.grant,
            task_id=task_id,
            provision_source=provision_source,
            now=now,
            read_locked=_read_canonical_locked_plan_access,
        )

    return read_current_provision_admission(prepared, read_access=read_access)
