"""Private exact v4 material-use plan and durable one-use readback.

Only the combined operation's committed current six-revision replacement can
select a native credential. No data read, token issue, route, CLI or dispatch
is registered by this owner. A separate worker requires fresh proof per read.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select

from app.bootstrap.remote_ssh_material_operator import MaterialHost
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.credential_evidence import _qualify_credential_evidence_selection
from app.infrastructure_automation.credential_grants import _latest_revision
from app.infrastructure_automation.remote_combined_technical_binding import (
    COMBINED_TECHNICAL_RESULT_OPERATION,
    CombinedTechnicalResultBinding,
)
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedWorkerStartEvidence,
    _transaction,
    current_combined_worker,
)
from app.infrastructure_automation.remote_combined_technical_replacement import (
    CombinedCredentialReplacementEvidence,
    current_combined_replacement,
)
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_CANDIDATE_SHA, TECHNICAL_PLAYBOOK
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.source import AutomationPilotDenied
from app.infrastructure_automation.ssh_host_key import qualify_ed25519_host_key
from app.models.audit import AuditEvent
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy
from app.models.secrets_pki import SecretProviderRepresentation
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.secrets_pki.native_credential_reader import NativeCredentialSelection, _paths

_HEX = re.compile(r'[a-f0-9]{64}')
_TRUST = re.compile(r'sha256:[a-f0-9]{64}')
_TARGET = 'automation_combined_technical_material_use'
_ACTION = 'automation.combined.technical_material_use_staged'


@dataclass(frozen=True, slots=True, repr=False)
class CombinedMaterialPlan:
    parameter_fingerprint: str
    start_fingerprint: str
    replacement_fingerprint: str
    native: NativeCredentialSelection
    hosts: tuple[MaterialHost, ...]
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class CombinedMaterialUseReceipt:
    fingerprint: str
    plan_fingerprint: str
    job_public_id: str
    start_fingerprint: str
    replacement_fingerprint: str
    expires_at: datetime


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Combined technical material selection is unavailable or unqualified')


def combined_material_plan_wire(plan: CombinedMaterialPlan) -> bytes:
    if type(plan) is not CombinedMaterialPlan:
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_technical_material_plan.v1',
            'parameter_fingerprint': plan.parameter_fingerprint,
            'start_fingerprint': plan.start_fingerprint,
            'replacement_fingerprint': plan.replacement_fingerprint,
            'selector': asdict(plan.native.selector),
            'path': plan.native.path,
            'deployment_evidence_ref': plan.native.deployment.evidence_ref,
            'hosts': [{**asdict(h), 'expires_at': h.expires_at.isoformat()} for h in plan.hosts],
            'expires_at': plan.expires_at.isoformat(),
        }
    )


def qualify_combined_material_plan(
    plan: object,
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    proof: CombinedCredentialReplacementEvidence,
    now: datetime,
) -> bool:
    try:
        if (
            type(plan) is not CombinedMaterialPlan
            or type(proof) is not CombinedCredentialReplacementEvidence
            or type(binding) is not CombinedTechnicalResultBinding
            or proof.review.predecessor.targets != targets
            or proof.review.predecessor.context_fingerprint != binding.target_review_fingerprint
            or proof.started.attempt.job_public_id != binding.job_public_id
            or plan.parameter_fingerprint != binding.statement()['parameter_fingerprint']
            or plan.start_fingerprint != proof.started.start_fingerprint
            or plan.replacement_fingerprint != proof.replacement_fingerprint
            or type(plan.native) is not NativeCredentialSelection
            or type(plan.hosts) is not tuple
            or len(plan.hosts) != 3
            or any(type(h) is not MaterialHost for h in plan.hosts)
            or len({h.policy_id for h in plan.hosts}) != 3
            or len({(h.address, h.port) for h in plan.hosts}) != 3
            or {(h.alias, h.asset_id) for h in plan.hosts} != {(t.alias, t.asset_id) for t in targets}
            or not now
            < plan.expires_at
            <= min(proof.started.attempt.consumed.expires_at, plan.native.deployment.expires_at)
        ):
            return False
        _paths(plan.native)
        members = proof.review.predecessor.context.inventory()
        # Every target comes from the exact new operation's committed replacement member.
        policies = {m.asset_id: (m.remote_policy_id, m.remote_revision + 1) for m in proof.review.members}
        for host in plan.hosts:
            member = members[host.asset_id]
            if (
                (host.address, host.port) != (member['address'], member['ssh_port'])
                or (host.policy_id, host.policy_revision) != policies[host.asset_id]
                or str(UUID(host.policy_id)) != host.policy_id
                or type(host.policy_revision) is not int
                or host.policy_revision <= 0
                or qualify_ed25519_host_key(host.public_key, expected_digest=host.host_key_digest) is None
                or type(host.credential_evidence_ref) is not str
                or _HEX.fullmatch(host.credential_evidence_ref) is None
                or type(host.trust_evidence_ref) is not str
                or _TRUST.fullmatch(host.trust_evidence_ref) is None
                or not plan.expires_at <= host.expires_at
            ):
                return False
        return True
    except Exception:
        return False


def resolve_current_combined_material_plan(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    read_current: Callable[[], CombinedControllerAuthority | None],
    start: CombinedWorkerStartEvidence,
    now: datetime,
) -> CombinedMaterialPlan | None:
    """Select native path/version only from independently current v4 active rows."""
    try:
        if not _transaction():
            return None
        worker = current_combined_worker(
            binding=binding, targets=targets, read_current=read_current, start=start, now=now
        )
        authority = read_current()
        if (
            worker is None
            or authority is None
            or type(authority.replacement_evidence) is not CombinedCredentialReplacementEvidence
        ):
            return None
        proof = authority.replacement_evidence
        if proof.started != worker:
            return None
        readback = current_combined_replacement(
            binding=binding, targets=targets, authority=authority, proof=proof, now=now
        )
        if readback is None:
            return None
        _, replacement = readback
        parts = {p.asset_id: p for p in replacement.members}
        if set(parts) != {t.asset_id for t in targets}:
            return None
        native = None
        hosts = []
        for target in sorted(targets, key=lambda t: t.alias):
            part = parts[target.asset_id]
            policy = db.session.get(
                ScopeAccessPolicy, part.remote_policy_id, populate_existing=True, with_for_update=True
            )
            row = db.session.get(
                AutomationCredentialScopeTarget, part.remote_policy_id, populate_existing=True, with_for_update=True
            )
            if (
                policy is None
                or row is None
                or (row.source_revision, row.operation_key) != (TECHNICAL_CANDIDATE_SHA, TECHNICAL_PLAYBOOK)
            ):
                return None
            active = _latest_revision(policy.id)
            selected = _qualify_credential_evidence_selection(policy, row, now=now)
            representation = db.session.get(
                SecretProviderRepresentation, row.secret_representation_id, populate_existing=True, with_for_update=True
            )
            if (
                active is None
                or selected is None
                or representation is None
                or active.lifecycle_status != 'active'
                or active.revision_number != part.remote_active_revision
                or policy.current_revision != active.revision_number
                or policy.principal_user_id != binding.actor_id
                or active.credential_evidence_ref != part.proof.evidence_ref
                or representation.path_sha256 != selected.selector.credential.path_sha256
                or part.trust.target.host_id != target.asset_id
                or part.trust.target.assignment_id != part.assignment_id
            ):
                return None
            selection = NativeCredentialSelection(selected.selector, selected.deployment, representation.path)
            _paths(selection)
            if native is None:
                native = selection
            elif native != selection:
                return None
            hosts.append(
                MaterialHost(
                    target.alias,
                    target.asset_id,
                    part.trust.target.address,
                    part.trust.target.ssh_port,
                    part.trust.public_key,
                    part.trust.target.host_key_digest,
                    policy.id,
                    active.revision_number,
                    part.proof.evidence_ref,
                    part.trust.evidence_ref,
                    min(active.effective_until, part.proof.expires_at, part.trust.expires_at),
                )
            )
        if native is None:
            return None
        plan = CombinedMaterialPlan(
            binding.statement()['parameter_fingerprint'],
            worker.start_fingerprint,
            replacement.fingerprint,
            native,
            tuple(hosts),
            min(worker.attempt.consumed.expires_at, native.deployment.expires_at, *(h.expires_at for h in hosts)),
        )
        return (
            plan
            if read_current() == authority
            and qualify_combined_material_plan(plan, binding=binding, targets=targets, proof=proof, now=now)
            else None
        )
    except Exception:
        return None


def _record(binding, plan):
    return {
        'schema_version': 1,
        'operation': COMBINED_TECHNICAL_RESULT_OPERATION,
        'job_public_id': binding.job_public_id,
        'parameter_fingerprint': binding.statement()['parameter_fingerprint'],
        'start_fingerprint': plan.start_fingerprint,
        'replacement_fingerprint': plan.replacement_fingerprint,
        'plan_fingerprint': sha256(combined_material_plan_wire(plan)).hexdigest(),
        'path_sha256': plan.native.selector.credential.path_sha256,
        'credential_version': plan.native.selector.credential.version,
        'host_count': len(plan.hosts),
        'expires_at': plan.expires_at.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def _rows(binding):
    return list(
        db.session.execute(
            select(AuditEvent)
            .where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == binding.job_public_id)
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        ).scalars()
    )


def _receipt(record, plan):
    return CombinedMaterialUseReceipt(
        payload_fingerprint(record),
        record['plan_fingerprint'],
        record['job_public_id'],
        plan.start_fingerprint,
        plan.replacement_fingerprint,
        plan.expires_at,
    )


def stage_combined_material_use(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    read_current: Callable[[], CombinedControllerAuthority | None],
    start: CombinedWorkerStartEvidence,
    now: datetime,
) -> CombinedMaterialUseReceipt | None:
    """Stage one redacted material-use marker, never read credential data."""
    try:
        if not _transaction():
            return None
        plan = resolve_current_combined_material_plan(
            binding=binding, targets=targets, read_current=read_current, start=start, now=now
        )
        if plan is None or _rows(binding):
            return None
        session = db.session()
        record = _record(binding, plan)
        receipt = _receipt(record, plan)
        with session.begin_nested():
            session.add(
                AuditEvent(
                    actor_user_id=binding.actor_id,
                    target_type=_TARGET,
                    target_id=binding.job_public_id,
                    action=_ACTION,
                    summary='Exact combined operation material-use intent; no host mutation or execution permission.',
                    metadata_json={**record, 'record_fingerprint': receipt.fingerprint},
                )
            )
            session.flush()
            if current_combined_material_use(
                binding=binding,
                targets=targets,
                read_current=read_current,
                start=start,
                now=max(now, datetime.now(UTC)),
            ) != (plan, receipt):
                raise _deny()
        return receipt
    except Exception:
        return None


def current_combined_material_use(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    read_current: Callable[[], CombinedControllerAuthority | None],
    start: CombinedWorkerStartEvidence,
    now: datetime,
) -> tuple[CombinedMaterialPlan, CombinedMaterialUseReceipt] | None:
    try:
        if not _transaction():
            return None
        plan = resolve_current_combined_material_plan(
            binding=binding, targets=targets, read_current=read_current, start=start, now=now
        )
        if plan is None:
            return None
        rows = _rows(binding)
        record = _record(binding, plan)
        receipt = _receipt(record, plan)
        if (
            len(rows) != 1
            or rows[0].actor_user_id != binding.actor_id
            or rows[0].action != _ACTION
            or rows[0].metadata_json != {**record, 'record_fingerprint': receipt.fingerprint}
            or now >= plan.expires_at
        ):
            return None
        return plan, receipt
    except Exception:
        return None
