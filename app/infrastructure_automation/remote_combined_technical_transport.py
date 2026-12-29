"""Canonical private combined v4 worker wire; never facts v1 or public API.

All expected authority is independently resolved by the deployment-owned
reader. Input bytes cannot appoint keys or select a provider, path or host.
No caller, native role registration, credential read or execution here.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.access.scope_policy import CredentialIssuerScope
from app.bootstrap.remote_ssh_material_operator import MaterialHost
from app.common.credential_version_proof import (
    CredentialVersionSelector,
    ProviderCredentialVersionSelector,
    _valid_provider_selector,
    canonical_statement,
)
from app.infrastructure_automation.remote_combined_technical_admission import (
    CombinedConsumedAttempt,
    verify_combined_attempt_admission,
)
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_context import CombinedTechnicalContextSnapshot
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedStagedAttempt,
    CombinedStartedAttempt,
    CombinedWorkerStartEvidence,
    _start_record,
)
from app.infrastructure_automation.remote_combined_technical_controller import (
    _record as attempt_record,
)
from app.infrastructure_automation.remote_combined_technical_material import (
    CombinedMaterialPlan,
    CombinedMaterialUseReceipt,
    _receipt,
    combined_material_plan_wire,
    qualify_combined_material_plan,
)
from app.infrastructure_automation.remote_combined_technical_material import (
    _record as material_record,
)
from app.infrastructure_automation.remote_combined_technical_replacement import (
    CombinedCredentialReplacementEvidence,
    CombinedCredentialReplacementReview,
    combined_replacement_statement,
)
from app.infrastructure_automation.remote_combined_technical_replacement import (
    _record as replacement_record,
)
from app.infrastructure_automation.remote_combined_technical_session import CombinedKeyOffer, CombinedWorkerAuthority
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    combined_technical_source_policy_blobs,
)
from app.infrastructure_automation.remote_credential_transition import _ReplacementMember
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_technical_context import (
    TechnicalDnsRequirement,
    TechnicalInventoryMember,
    TechnicalReviewContext,
)
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from app.secrets_pki.issuer_authority import resolve_deployment_authority
from app.secrets_pki.native_credential_reader import NativeCredentialSelection

MAX_COMBINED_RESULT_WIRE = 147456
MAX_COMBINED_FRAME = 2 * MAX_COMBINED_RESULT_WIRE + 512
_MAX_INTAKE = 32768
_MAX_START = 65536
_MAX_MATERIAL = 65536


@dataclass(frozen=True, slots=True, repr=False)
class CombinedWorkerIntake:
    binding: CombinedTechnicalResultBinding
    targets: tuple[RemoteFactsTarget, ...]
    attempt: CombinedStagedAttempt
    task_id: str
    started_at: datetime


def _deny() -> ValueError:
    return ValueError('Combined technical private transport refused')


def _value(value):
    if type(value) is datetime:
        return value.isoformat()
    if type(value) is bytes:
        return value.hex()
    if type(value) is dict:
        return {k: _value(v) for k, v in value.items()}
    if type(value) in (tuple, list):
        return [_value(v) for v in value]
    return value


def _data(obj):
    return _value(asdict(obj))


def _obj(raw: bytes, keys: set[str], *, limit: int, schema: str, optional_keys: frozenset[str] = frozenset()) -> dict:
    if type(raw) is not bytes or not 0 < len(raw) <= limit:
        raise _deny()
    row = json.loads(raw)
    if (
        type(row) is not dict
        or set(row) not in (keys | {'schema'}, keys | {'schema'} | optional_keys)
        or row['schema'] != schema
        or canonical_statement(row) != raw
    ):
        raise _deny()
    return row


def _fields(row, kind):
    if type(row) is not dict or set(row) != {f.name for f in fields(kind)}:
        raise _deny()
    return row


def _bytes(value: object, *, length: int | None = None, maximum: int = 16384) -> bytes:
    if type(value) is not str or not 0 < len(value) <= maximum * 2 or len(value) % 2:
        raise _deny()
    raw = bytes.fromhex(value)
    if raw.hex() != value or (length is not None and len(raw) != length):
        raise _deny()
    return raw


def _binding(row: dict) -> CombinedTechnicalResultBinding:
    _fields(row, CombinedTechnicalResultBinding)
    binding = CombinedTechnicalResultBinding(**row)
    binding.statement()
    return binding


def _attempt(row: dict) -> CombinedStagedAttempt:
    _fields(row, CombinedStagedAttempt)
    consumed = dict(_fields(row['consumed'], CombinedConsumedAttempt))
    for field in ('consumed_at', 'freshness_expires_at', 'expires_at'):
        consumed[field] = _timestamp(consumed[field])
    return CombinedStagedAttempt(**{**row, 'consumed': CombinedConsumedAttempt(**consumed)})


def intake_wire(intake: CombinedWorkerIntake) -> bytes:
    return canonical_statement({'schema': 'kaori.automation.combined_worker_intake.v1', **_data(intake)})


def decode_combined_intake(
    raw: bytes,
    authority: CombinedControllerAuthority,
    *,
    expected_task_id: str,
    expected_connection_id: int,
    now: datetime,
) -> CombinedWorkerIntake | None:
    """Verify exact one-use signed scope against independently mounted authority."""
    try:
        from uuid import UUID

        row = _obj(
            raw,
            {'binding', 'targets', 'attempt', 'task_id', 'started_at'},
            limit=_MAX_INTAKE,
            schema='kaori.automation.combined_worker_intake.v1',
        )
        binding = _binding(row['binding'])
        targets = tuple(RemoteFactsTarget(**_fields(t, RemoteFactsTarget)) for t in row['targets'])
        attempt = _attempt(row['attempt'])
        start = _timestamp(row['started_at'])
        profile, policy = combined_technical_source_policy_blobs()
        if (
            type(authority) is not CombinedControllerAuthority
            or authority.replacement_evidence is not None
            or binding.connection_id != expected_connection_id
            or str(UUID(expected_task_id)) != expected_task_id
            or row['task_id'] != expected_task_id
            or authority.source.revision != TECHNICAL_CANDIDATE_SHA
            or authority.source.fingerprint != binding.source_review_fingerprint
            or (authority.source.profile_blob, authority.source.policy_blob) != (profile, policy)
            or authority.source.execution_authorized is not False
            or authority.source.mutation_authorized is not False
            or type(authority.result_root_key) is not bytes
            or len(authority.result_root_key) != 32
            or type(authority.reviewer_key) is not bytes
            or len(authority.reviewer_key) != 32
            or len(
                {
                    authority.result_root_key,
                    authority.reviewer_key,
                    authority.evidence.observer_key,
                    authority.evidence.maker_key,
                    authority.evidence.checker_key,
                }
            )
            != 5
            or not _digest(authority.result_root_authority_ref)
            or not _digest(authority.reviewer_authority_ref)
            or len(
                {
                    authority.result_root_authority_ref,
                    authority.reviewer_authority_ref,
                    authority.evidence.observer_authority_ref,
                    authority.evidence.maker_authority_ref,
                    authority.evidence.checker_authority_ref,
                }
            )
            != 5
            or attempt.job_public_id != binding.job_public_id
            or attempt.execution_authorized is not False
            or attempt.mutation_authorized is not False
            or attempt.consumed.execution_authorized is not False
            or attempt.consumed.mutation_authorized is not False
            or type(attempt.consumed.use_limit) is not int
            or not attempt.consumed.consumed_at <= start <= now < attempt.consumed.expires_at
            or now - start > timedelta(seconds=5)
        ):
            return None
        verified = verify_combined_attempt_admission(
            binding=binding, targets=targets, evidence=authority.evidence, consumed_at=attempt.consumed.consumed_at
        )
        if (
            verified != attempt.consumed
            or payload_fingerprint(attempt_record(binding, verified, authority)) != attempt.consumption_fingerprint
        ):
            return None
        intake = CombinedWorkerIntake(binding, targets, attempt, row['task_id'], start)
        return intake if intake_wire(intake) == raw else None
    except Exception:
        return None


def _launch_observation(row):
    from app.infrastructure_automation.remote_combined_technical_lifecycle import (
        CombinedLaunchReservation,
        CombinedLifecycleObservation,
    )

    value = dict(_fields(row, CombinedLifecycleObservation))
    value['reservation'] = CombinedLaunchReservation(**_fields(value['reservation'], CombinedLaunchReservation))
    value['offer_key'] = _bytes(value['offer_key'], length=32)
    value['observed_at'] = _timestamp(value['observed_at'])
    value['expires_at'] = _timestamp(value['expires_at'])
    value['signature'] = _bytes(value['signature'], length=64)
    return CombinedLifecycleObservation(**value)


def _worker_start(row):
    s = _fields(row, CombinedWorkerStartEvidence)
    offer = _fields(s['offer'], CombinedKeyOffer)
    o = CombinedKeyOffer(_bytes(offer['public_key'], length=32), _bytes(offer['signature'], length=64))
    w = dict(_fields(s['authority'], CombinedWorkerAuthority))
    for key, length in (('root_public_key', 32), ('reviewer_public_key', 32), ('receipt_wire', None)):
        w[key] = _bytes(w[key], length=length)
    return CombinedWorkerStartEvidence(
        o,
        CombinedWorkerAuthority(**w),
        _bytes(s['reviewer_signature'], length=64),
        _timestamp(s['started_at']),
        _launch_observation(s['observation']),
    )


def start_wire(start: CombinedWorkerStartEvidence, started: CombinedStartedAttempt) -> bytes:
    return canonical_statement(
        {'schema': 'kaori.automation.combined_worker_start.v1', 'start': _data(start), 'started': _data(started)}
    )


def decode_combined_start(
    raw: bytes,
    intake: CombinedWorkerIntake,
    authority: CombinedControllerAuthority,
    *,
    local_offer: CombinedKeyOffer,
    now: datetime,
) -> tuple[CombinedWorkerStartEvidence, CombinedStartedAttempt] | None:
    try:
        row = _obj(raw, {'start', 'started'}, limit=_MAX_START, schema='kaori.automation.combined_worker_start.v1')
        start = _worker_start(row['start'])
        o = start.offer
        v = _fields(row['started'], CombinedStartedAttempt)
        started = CombinedStartedAttempt(
            **{**v, 'attempt': _attempt(v['attempt']), 'started_at': _timestamp(v['started_at'])}
        )
        if (
            o != local_offer
            or start.started_at != intake.started_at
            or started.started_at != intake.started_at
            or start.authority.task_id != intake.task_id
            or started.task_id != intake.task_id
            or started.attempt != intake.attempt
            or started.execution_authorized is not False
            or started.mutation_authorized is not False
            or start.authority.parameter_fingerprint != intake.binding.statement()['parameter_fingerprint']
            or started.start_fingerprint
            != payload_fingerprint(_start_record(intake.binding, intake.attempt, authority, start, now))
        ):
            return None
        return (start, started) if start_wire(start, started) == raw else None
    except Exception:
        return None


def _context(row: dict) -> CombinedTechnicalContextSnapshot:
    _fields(row, CombinedTechnicalContextSnapshot)
    context = _fields(row['context'], TechnicalReviewContext)
    c = TechnicalReviewContext(
        **{
            **context,
            'members': tuple(
                TechnicalInventoryMember(**_fields(m, TechnicalInventoryMember)) for m in context['members']
            ),
            'dns_requirements': tuple(
                TechnicalDnsRequirement(**_fields(d, TechnicalDnsRequirement)) for d in context['dns_requirements']
            ),
        }
    )
    return CombinedTechnicalContextSnapshot(
        **{
            **row,
            'context': c,
            'targets': tuple(RemoteFactsTarget(**_fields(t, RemoteFactsTarget)) for t in row['targets']),
            'expires_at': _timestamp(row['expires_at']),
        }
    )


def _replacement_review(row):
    r = _fields(row, CombinedCredentialReplacementReview)
    members = tuple(
        _ReplacementMember(**{**_fields(m, _ReplacementMember), 'expires_at': _timestamp(m['expires_at'])})
        for m in r['members']
    )
    return CombinedCredentialReplacementReview(
        _context(r['predecessor']), members, r['fingerprint'], _timestamp(r['expires_at'])
    )


def _replacement(row: dict, started: CombinedStartedAttempt) -> CombinedCredentialReplacementEvidence:
    if set(row) != {'review', 'reviewer_signature', 'replacement_fingerprint', 'marker_fingerprint'}:
        raise _deny()
    return CombinedCredentialReplacementEvidence(
        _replacement_review(row['review']),
        started,
        _bytes(row['reviewer_signature'], length=64),
        row['replacement_fingerprint'],
        row['marker_fingerprint'],
    )


def material_wire(
    replacement: CombinedCredentialReplacementEvidence, plan: CombinedMaterialPlan, receipt: CombinedMaterialUseReceipt
) -> bytes:
    data = _data(replacement)
    del data['started']
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_worker_material.v1',
            'replacement': data,
            'plan': combined_material_plan_wire(plan).hex(),
            'receipt': _data(receipt),
        }
    )


def _plan(raw: bytes, *, now: datetime) -> CombinedMaterialPlan:
    row = _obj(
        raw,
        {
            'parameter_fingerprint',
            'start_fingerprint',
            'replacement_fingerprint',
            'selector',
            'path',
            'deployment_evidence_ref',
            'hosts',
            'expires_at',
        },
        limit=16384,
        schema='kaori.automation.combined_technical_material_plan.v1',
    )
    selector = dict(_fields(row['selector'], ProviderCredentialVersionSelector))
    selector['credential'] = CredentialVersionSelector(**_fields(selector['credential'], CredentialVersionSelector))
    selection = ProviderCredentialVersionSelector(**selector)
    if not _valid_provider_selector(selection):
        raise _deny()
    credential = selection.credential
    scope = CredentialIssuerScope(
        credential.integration_instance_id,
        selection.provider_key,
        credential.provider_namespace,
        credential.mount,
        selection.deployment_ref,
    )
    deployment = resolve_deployment_authority(scope, now=now)
    if deployment is None or deployment.evidence_ref != row['deployment_evidence_ref']:
        raise _deny()
    hosts = tuple(
        MaterialHost(**{**_fields(h, MaterialHost), 'expires_at': _timestamp(h['expires_at'])}) for h in row['hosts']
    )
    plan = CombinedMaterialPlan(
        row['parameter_fingerprint'],
        row['start_fingerprint'],
        row['replacement_fingerprint'],
        NativeCredentialSelection(selection, deployment, row['path']),
        hosts,
        _timestamp(row['expires_at']),
    )
    if combined_material_plan_wire(plan) != raw:
        raise _deny()
    return plan


def decode_combined_material(
    raw: bytes,
    intake: CombinedWorkerIntake,
    started: CombinedStartedAttempt,
    authority: CombinedControllerAuthority,
    *,
    now: datetime,
) -> tuple[CombinedCredentialReplacementEvidence, CombinedMaterialPlan, CombinedMaterialUseReceipt] | None:
    """Rebuild from fixed native selection and exact signed review; no key data on pipe."""
    try:
        row = _obj(
            raw,
            {'replacement', 'plan', 'receipt'},
            limit=_MAX_MATERIAL,
            schema='kaori.automation.combined_worker_material.v1',
        )
        proof = _replacement(row['replacement'], started)
        ctx = proof.review.predecessor
        binding = intake.binding
        if (
            started.attempt != intake.attempt
            or started.task_id != intake.task_id
            or started.started_at != intake.started_at
            or ctx.targets != intake.targets
            or ctx.context_fingerprint != binding.target_review_fingerprint
            or ctx.context.fingerprint(intake.targets) != binding.target_review_fingerprint
            or ctx.source_revision != authority.source.revision
            or ctx.execution_environment_digest != binding.ee_digest
            or ctx.context.host_registry_fingerprint != binding.host_registry_fingerprint
            or ctx.context.host_access_fingerprint != binding.host_access_fingerprint
            or ctx.context.inventory_store_binding != binding.inventory_store_binding
            or ctx.context.dns_policy_ref != authority.dns_policy_ref
            or ctx.context.dns_requirements != authority.dns_requirements
            or ctx.execution_authorized is not False
            or ctx.mutation_authorized is not False
            or not now < proof.review.expires_at <= ctx.expires_at
            or not _digest(proof.replacement_fingerprint)
            or proof.marker_fingerprint != payload_fingerprint(replacement_record(binding, proof))
        ):
            return None
        Ed25519PublicKey.from_public_bytes(authority.reviewer_key).verify(
            proof.reviewer_signature, combined_replacement_statement(binding, proof.review, started)
        )
        plan = _plan(_bytes(row['plan']), now=now)
        r = _fields(row['receipt'], CombinedMaterialUseReceipt)
        receipt = CombinedMaterialUseReceipt(**{**r, 'expires_at': _timestamp(r['expires_at'])})
        if (
            not qualify_combined_material_plan(plan, binding=binding, targets=intake.targets, proof=proof, now=now)
            or receipt != _receipt(material_record(binding, plan), plan)
            or receipt.plan_fingerprint != sha256(combined_material_plan_wire(plan)).hexdigest()
        ):
            return None
        return (proof, plan, receipt) if material_wire(proof, plan, receipt) == raw else None
    except Exception:
        return None
