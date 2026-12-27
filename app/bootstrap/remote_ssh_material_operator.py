"""Private post-start exact material selection and one-use audit (#5204).

No provider data read or token issuance. The deployment transaction owner
must commit the exact use marker, then the independent reviewer may authorize
only its current readback. Paths and endpoint data stay in protected transport;
ordinary Activity Audit retains redacted identifiers and fingerprints.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network

from sqlalchemy import select

from app.access.scope_policy import CredentialIssuerScope
from app.bootstrap.result_key_operator import ResultKeyContext, _project, context_wire, valid_result_context
from app.common.credential_version_proof import (
    CredentialVersionSelector,
    ProviderCredentialVersionSelector,
    canonical_statement,
)
from app.extensions.db import db
from app.infrastructure_automation.credential_evidence import (
    _qualify_credential_evidence_selection,
)
from app.infrastructure_automation.credential_grants import _latest_revision
from app.infrastructure_automation.remote_credential_readback import _ReplacementReadback
from app.infrastructure_automation.remote_facts_attempt_state import _BoundOwnerAttempt
from app.infrastructure_automation.remote_paired_activation import (
    _TARGET,
    CurrentPairedRemoteActivation,
    _decode_predecessor,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest, _time
from app.infrastructure_automation.remote_runtime_preparation import _qualified_transaction
from app.infrastructure_automation.ssh_host_key import qualify_ed25519_host_key
from app.models.audit import AuditEvent
from app.models.scope_access import AutomationCredentialScopeTarget, ScopeAccessPolicy
from app.models.secrets_pki import SecretProviderRepresentation
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.secrets_pki.issuer_authority import resolve_deployment_authority
from app.secrets_pki.native_credential_reader import NativeCredentialSelection, _paths
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment

_USE_TARGET = 'automation_remote_material_use'
_USE_ACTION = 'automation.remote.material_use_staged'
_PRIVATE = tuple(IPv4Network(cidr) for cidr in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


@dataclass(frozen=True, slots=True, repr=False)
class MaterialHost:
    alias: str
    asset_id: str
    address: str
    port: int
    public_key: str
    host_key_digest: str
    policy_id: str
    policy_revision: int
    credential_evidence_ref: str
    trust_evidence_ref: str
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class MaterialReadPlan:
    context_sha256: str
    native: NativeCredentialSelection
    hosts: tuple[MaterialHost, ...]
    expires_at: datetime


def _encoded(plan: MaterialReadPlan) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.remote_material_plan.v1',
            'context_sha256': plan.context_sha256,
            'selector': asdict(plan.native.selector),
            'path': plan.native.path,
            'deployment_evidence_ref': plan.native.deployment.evidence_ref,
            'hosts': [{**asdict(host), 'expires_at': host.expires_at.isoformat()} for host in plan.hosts],
            'expires_at': plan.expires_at.isoformat(),
        }
    )


def _valid(plan: MaterialReadPlan, context: ResultKeyContext, *, now: datetime) -> bool:
    try:
        _paths(plan.native)
        if (
            type(plan) is not MaterialReadPlan
            or context.started_at is None
            or plan.context_sha256 != sha256(context_wire(context)).hexdigest()
            or not now < plan.expires_at <= min(context.expires_at, plan.native.deployment.expires_at)
            or len(plan.hosts) != 3
            or len({h.policy_id for h in plan.hosts}) != 3
            or {(h.alias, h.asset_id) for h in plan.hosts} != {(t.alias, t.asset_id) for t in context.targets}
            or len({(h.address, h.port) for h in plan.hosts}) != 3
        ):
            return False
        for host in plan.hosts:
            if (
                type(host) is not MaterialHost
                or type(host.port) is not int
                or not 1 <= host.port <= 65535
                or str(IPv4Address(host.address)) != host.address
                or not any(IPv4Address(host.address) in n for n in _PRIVATE)
                or qualify_ed25519_host_key(host.public_key, expected_digest=host.host_key_digest) is None
                or type(host.policy_revision) is not int
                or host.policy_revision <= 0
                or not _digest(host.credential_evidence_ref)
                # ConsoleEvidence uses its canonical algorithm-prefixed fingerprint.
                # Credential evidence is separately a raw SHA-256 hex digest.
                or not (
                    isinstance(host.trust_evidence_ref, str)
                    and host.trust_evidence_ref.startswith('sha256:')
                    and _digest(host.trust_evidence_ref.removeprefix('sha256:'))
                )
                or not plan.expires_at <= host.expires_at
            ):
                return False
        return True
    except Exception:
        return False


def decode_material_plan(raw: bytes, context: ResultKeyContext, *, now: datetime) -> MaterialReadPlan | None:
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 16384:
            return None
        obj = json.loads(raw)
        selected = dict(obj['selector'])
        selected['credential'] = CredentialVersionSelector(**selected['credential'])
        selector = ProviderCredentialVersionSelector(**selected)
        c = selector.credential
        scope = CredentialIssuerScope(
            c.integration_instance_id, selector.provider_key, c.provider_namespace, c.mount, selector.deployment_ref
        )
        deployment = resolve_deployment_authority(scope, now=now)
        expires = _time(obj['expires_at'])
        if deployment is None or deployment.evidence_ref != obj['deployment_evidence_ref'] or expires is None:
            return None
        hosts = []
        for member in obj['hosts']:
            deadline = _time(member['expires_at'])
            if deadline is None:
                return None
            hosts.append(MaterialHost(**{**member, 'expires_at': deadline}))
        plan = MaterialReadPlan(
            obj['context_sha256'], NativeCredentialSelection(selector, deployment, obj['path']), tuple(hosts), expires
        )
        return plan if _valid(plan, context, now=now) and _encoded(plan) == raw else None
    except Exception:
        return None


def _read_locked_plan(
    p: PrincipalAppointment, context: ResultKeyContext, replacement: _ReplacementReadback
) -> MaterialReadPlan | None:
    """Private material selection under an independently checked locked context."""
    try:
        now = datetime.now(UTC)
        if not valid_result_context(p, context, now=now) or context.started_at is None:
            return None
        rows = (
            db.session.execute(
                select(AuditEvent)
                .where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == context.scope['request_fingerprint'])
                .limit(2)
                .with_for_update(of=AuditEvent)
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        if len(rows) != 1 or not isinstance(rows[0].metadata_json, dict):
            return None
        record = rows[0].metadata_json
        if record.get('record_fingerprint') != context.checkpoint_fingerprint:
            return None
        _, review = _decode_predecessor(record['predecessor'])
        actor = record['maker_id']
        selection = None
        hosts = []
        # The initial replacement pass already locked and independently
        # qualified the exact public proof/trust values for these members.
        # A separate final complete replacement pass must match this entire
        # selection before any private material plan is returned.
        if len(replacement.members) != 3:
            return None
        qualified = {part.assignment_id: part for part in replacement.members}
        if len(qualified) != 3:
            return None
        for member in sorted(review.members, key=lambda m: m.assignment_id):
            part = qualified.get(member.assignment_id)
            if part is None or (
                part.asset_id,
                part.local_policy_id,
                part.remote_policy_id,
                part.remote_active_revision,
            ) != (member.asset_id, member.local_policy_id, member.remote_policy_id, member.remote_revision + 1):
                return None
            local = db.session.get(
                ScopeAccessPolicy, member.local_policy_id, populate_existing=True, with_for_update=True
            )
            remote = db.session.get(
                ScopeAccessPolicy, member.remote_policy_id, populate_existing=True, with_for_update=True
            )
            lt = db.session.get(
                AutomationCredentialScopeTarget, member.local_policy_id, populate_existing=True, with_for_update=True
            )
            rt = db.session.get(
                AutomationCredentialScopeTarget, member.remote_policy_id, populate_existing=True, with_for_update=True
            )
            if local is None or remote is None or lt is None or rt is None:
                return None
            ts = datetime.now(UTC)
            typed, trust = part.proof, part.trust
            issuer = _qualify_credential_evidence_selection(remote, rt, now=ts)
            active = _latest_revision(remote.id)
            representation = db.session.get(
                SecretProviderRepresentation, rt.secret_representation_id, populate_existing=True, with_for_update=True
            )
            if (
                typed is None
                or issuer is None
                or trust is None
                or active is None
                or representation is None
                or active.revision_number != member.remote_revision + 1
                or active.lifecycle_status != 'active'
                or active.credential_evidence_ref != typed.evidence_ref
                or remote.principal_user_id != actor
                or remote.current_revision != active.revision_number
                or trust.target.assignment_id != member.assignment_id
                or trust.target.host_id != member.asset_id
                or representation.path_sha256 != issuer.selector.credential.path_sha256
            ):
                return None
            selected = NativeCredentialSelection(issuer.selector, issuer.deployment, representation.path)
            _paths(selected)
            if selection is None:
                selection = selected
            elif selection != selected:
                return None
            hosts.append(
                MaterialHost(
                    f'kaori-{member.assignment_id}',
                    member.asset_id,
                    trust.target.address,
                    trust.target.ssh_port,
                    trust.public_key,
                    trust.target.host_key_digest,
                    remote.id,
                    active.revision_number,
                    typed.evidence_ref,
                    trust.evidence_ref,
                    min(active.effective_until, trust.expires_at, typed.expires_at),
                )
            )
        if selection is None:
            return None
        plan = MaterialReadPlan(
            sha256(context_wire(context)).hexdigest(),
            selection,
            tuple(hosts),
            min(context.expires_at, selection.deployment.expires_at, *(host.expires_at for host in hosts)),
        )
        return plan if _valid(plan, context, now=datetime.now(UTC)) else None
    except Exception:
        return None


def _resolve_plan(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    source_path: str,
    *,
    _validate_plan: Callable[[MaterialReadPlan], bool] | None = None,
    _capture_owner: Callable[[_BoundOwnerAttempt], None] | None = None,
) -> MaterialReadPlan | None:
    """Compose one exact material selection between independent paired passes.

    The authenticated started context must match both projections. The
    callback only derives a private read plan from the actual locked rows;
    final replacement/credential/trust and receipt readback can still deny it.
    """
    selection: MaterialReadPlan | None = None

    def validate(actual: ResultKeyContext, current: CurrentPairedRemoteActivation) -> bool:
        nonlocal selection
        if actual != context or current.replacement is None:
            return False
        selection = _read_locked_plan(p, actual, current.replacement)
        return selection is not None and (_validate_plan is None or _validate_plan(selection))

    try:
        if (
            _project(p, context.scope, source_path, _validate_context=validate, _capture_owner=_capture_owner)
            != context
        ):
            return None
        return selection if selection is not None and _valid(selection, context, now=datetime.now(UTC)) else None
    except Exception:
        return None


@dataclass(frozen=True, slots=True, repr=False)
class MaterialUseReceipt:
    fingerprint: str
    plan_fingerprint: str
    job_public_id: str
    expires_at: datetime


def _use_scope(plan: MaterialReadPlan, context: ResultKeyContext) -> dict:
    return {
        'schema_version': 1,
        'status': 'material_use_staged',
        'job_public_id': context.binding.job_public_id,
        'checkpoint_fingerprint': context.checkpoint_fingerprint,
        'start_fingerprint': context.start_fingerprint,
        'plan_fingerprint': sha256(_encoded(plan)).hexdigest(),
        'path_sha256': plan.native.selector.credential.path_sha256,
        'credential_version': plan.native.selector.credential.version,
        'host_count': len(plan.hosts),
        'expires_at': plan.expires_at.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def stage_material_use(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    *,
    source_path: str,
    _capture_current: Callable[[MaterialReadPlan, MaterialUseReceipt], bool] | None = None,
) -> MaterialUseReceipt | None:
    """Stage one redacted mandatory use marker. Caller owns the commit."""
    try:
        if not _qualified_transaction():
            return None
        session = db.session()
        plan = _resolve_plan(p, context, source_path)
        if plan is None:
            return None
        public_id = context.binding.job_public_id
        if (
            session.execute(
                select(AuditEvent.id)
                .where(AuditEvent.target_type == _USE_TARGET, AuditEvent.target_id == public_id)
                .limit(1)
            ).first()
            is not None
        ):
            return None
        material = _use_scope(plan, context)
        fingerprint = payload_fingerprint(material)
        with session.begin_nested():
            # Actor attribution comes from the already locked canonical job.
            from app.infrastructure_automation.remote_facts_attempt_state import _lock_job

            job = _lock_job(public_id)
            if job is None or job.requested_by_user_id is None:
                raise ValueError
            session.add(
                AuditEvent(
                    actor_user_id=job.requested_by_user_id,
                    target_type=_USE_TARGET,
                    target_id=public_id,
                    action=_USE_ACTION,
                    summary='Exact SSH material-use intent; no host mutation or execution authority.',
                    metadata_json={**material, 'record_fingerprint': fingerprint},
                )
            )
            session.flush()
            receipt = MaterialUseReceipt(fingerprint, material['plan_fingerprint'], public_id, plan.expires_at)
            if _capture_current is None:
                if _resolve_plan(p, context, source_path) != plan:
                    raise ValueError
            else:
                # Private owner sink receives only this fully requalified marker
                # and plan. It may reject; never substitutes a plan or receipt.
                if current_material_use(p, context, source_path=source_path) != (plan, receipt):
                    raise ValueError
                if not _capture_current(plan, receipt):
                    raise ValueError
        return receipt
    except Exception:
        return None


def current_material_use(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    *,
    source_path: str,
    _capture_owner: Callable[[_BoundOwnerAttempt], None] | None = None,
) -> tuple[MaterialReadPlan, MaterialUseReceipt] | None:
    """Read exact committed one-use marker within two independent authority passes."""
    try:
        if not _qualified_transaction():
            return None
        public_id = context.binding.job_public_id
        receipt: MaterialUseReceipt | None = None

        def validate(plan: MaterialReadPlan) -> bool:
            nonlocal receipt
            rows = (
                db.session.execute(
                    select(AuditEvent)
                    .where(AuditEvent.target_type == _USE_TARGET, AuditEvent.target_id == public_id)
                    .limit(2)
                    .with_for_update(of=AuditEvent)
                    .execution_options(populate_existing=True)
                )
                .scalars()
                .all()
            )
            material = _use_scope(plan, context)
            fingerprint = payload_fingerprint(material)
            from app.infrastructure_automation.remote_facts_attempt_state import _lock_job

            job = _lock_job(public_id)
            if (
                len(rows) != 1
                or job is None
                or rows[0].actor_user_id != job.requested_by_user_id
                or rows[0].action != _USE_ACTION
                or rows[0].metadata_json != {**material, 'record_fingerprint': fingerprint}
            ):
                return False
            receipt = MaterialUseReceipt(fingerprint, material['plan_fingerprint'], public_id, plan.expires_at)
            return True

        owner_kwargs = {'_capture_owner': _capture_owner} if _capture_owner is not None else {}
        plan = _resolve_plan(p, context, source_path, _validate_plan=validate, **owner_kwargs)
        return (plan, receipt) if plan is not None and receipt is not None else None
    except Exception:
        return None
