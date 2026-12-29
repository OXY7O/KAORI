"""Redacted historical source/EE correlation, not current or official admission.

Only the original qualified observer content hash and strict public registry
records/proofs are retained. Docker consumers, mounts, labels, local paths,
transport reviewer packets and native credentials are never archived.
The durable owner must supply the exact terminal admission binding, trusted
installed native pins and original signed admission evidence. No old target
snapshot is retained or required. Separate
terminal review, latest/current scope, remote cessation and source/EE
admission are still required. No role, signer or dispatcher is registered.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256

from sqlalchemy import select

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation import remote_combined_technical_controller as controller
from app.infrastructure_automation import remote_combined_technical_request as requests
from app.infrastructure_automation.remote_combined_technical_admission import verify_combined_attempt_admission
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_source import CombinedTechnicalSourceReview
from app.infrastructure_automation.remote_combined_technical_transport import _bytes, _data, _fields, _obj
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from scripts.devcontainer import worker_combined_technical_decisions as decisions
from scripts.devcontainer.worker_authority_observation import _qualified, selected_ee_release
from scripts.devcontainer.worker_authority_principals import (
    RoleProof,
    appointment_fingerprint,
    observer_content_ref,
    registry_content_ref,
    verify_role_proof,
)
from scripts.devcontainer.worker_combined_technical_authority import qualify_combined_native_pins
from scripts.devcontainer.worker_combined_technical_decision_transport import _registry

_SCHEMA = 'kaori.automation.combined_source_review_archive.v1'
_FLAGS = {
    'execution_authorized': False,
    'mutation_authorized': False,
    'source_ee_admission_verified': False,
    'full_preflight_verified': False,
}
_FIELDS = {
    'appointment_fingerprint',
    'selector',
    'observer_content_ref',
    'native_measurement_ref',
    'worker_registry',
    'ee_registry',
    'observer_proof',
    'registry_proofs',
    *_FLAGS,
}
MAX_SOURCE_ARCHIVE_BYTES = 32768


@dataclass(frozen=True, slots=True, repr=False)
class HistoricalSourceReview:
    job_public_id: str
    worker_review_fingerprint: str
    archive_fingerprint: str
    execution_authorized: bool = False
    mutation_authorized: bool = False
    source_ee_admission_verified: bool = False
    full_preflight_verified: bool = False


def _deny():
    return ValueError('Historical combined source review unavailable or unqualified')


def _worker_ref(selector, observer_ref, native_ref, worker, ee):
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_worker_review.v1',
                'selector': selector,
                'observer_content_ref': observer_ref,
                'worker_registry_ref': registry_content_ref(worker),
                'ee_registry_ref': registry_content_ref(ee),
                'native_measurement_ref': native_ref,
            }
        )
    ).hexdigest()


def _proof(row):
    row = _fields(row, RoleProof)
    return RoleProof(_bytes(row['statement']), _bytes(row['signature'], length=64), row['nonce'])


def _encode_source_review_archive(p, request, observation, binding):
    """Capture only the safe preimage of the already qualified measurement.

    The native decision bridge calls this after its exact current signed
    decision succeeds. These bytes are a candidate, never an owner receipt.
    No extra owner exchange or raw Docker/transport context is persisted.
    """
    selector = decisions.combined_observation_selector(request)
    observer_ref = observer_content_ref(selector, observation.paired)
    native_ref = observation.paired.measurement_evidence_ref
    if (
        registry_content_ref(observation.worker_registry) == registry_content_ref(observation.ee_registry)
        or _worker_ref(selector, observer_ref, native_ref, observation.worker_registry, observation.ee_registry)
        != binding.worker_review_fingerprint
    ):
        raise _deny()
    raw = canonical_statement(
        {
            'schema': _SCHEMA,
            'appointment_fingerprint': appointment_fingerprint(p),
            'selector': selector,
            'observer_content_ref': observer_ref,
            'native_measurement_ref': native_ref,
            'worker_registry': _data(observation.worker_registry),
            'ee_registry': _data(observation.ee_registry),
            'observer_proof': _data(observation.observer_proof),
            'registry_proofs': [_data(proof) for proof in observation.registry_proofs],
            **_FLAGS,
        }
    )
    if not 0 < len(raw) <= MAX_SOURCE_ARCHIVE_BYTES:
        raise _deny()
    return raw


def prepare_source_review_archive(p, runtime_pins, roots, request, observation, measured, *, now, read_current):
    """Prepare only from the exact already-qualified measurement; no new signing."""
    try:
        intent = decisions.prepare_combined_native_intent(
            p, runtime_pins, roots, request, observation, measured, now=now, read_current=read_current
        )
        if intent is None:
            raise _deny()
        return _encode_source_review_archive(p, request, observation, intent.binding)
    except Exception:
        return None


def _original_row(target_type, action, binding):
    rows = list(
        db.session.execute(
            select(AuditEvent)
            .where(
                AuditEvent.target_type == target_type,
                AuditEvent.target_id == str(binding.connection_id),
                AuditEvent.action == action,
                AuditEvent.metadata_json['job_public_id'].as_string() == binding.job_public_id,
            )
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        ).scalars()
    )
    if len(rows) != 1:
        raise _deny()
    return rows[0]


def _historical_owner_readback(binding, authority, consumed):
    """Derive original selector from durable request/ACK and consume marker.

    No old target snapshot or current permission lookup is needed. The exact
    original binding, source/target references and ACK are locked and checked
    against the independently signed historical measurement and consumption.
    Caller owns a clean protected DB transaction; terminal and latest/current
    scope qualification remain separate.
    """
    if not controller._transaction():
        raise _deny()
    statement = binding.statement()
    job = db.session.execute(
        select(JobExecution)
        .where(JobExecution.public_id == binding.job_public_id)
        .with_for_update(of=JobExecution)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if (
        job is None
        or job.operation != controller.COMBINED_TECHNICAL_RESULT_OPERATION
        or job.requested_by_user_id != binding.actor_id
        or job.integration_instance_id != binding.connection_id
        or job.max_attempts != 1
        or job.parameter_fingerprint != statement['parameter_fingerprint']
        or payload_fingerprint({k: v for k, v in job.payload_json.items() if k != '_progress'})
        != job.parameter_fingerprint
        or job.queued_at != consumed.consumed_at
        or job.expires_at != consumed.expires_at
    ):
        raise _deny()
    original_request = _original_row(requests._REQUEST_TARGET, requests._REQUEST_ACTION, binding)
    request = requests._historical(original_request, binding.connection_id)
    scope = {
        key: statement[key]
        for key in (
            'connection_id',
            'actor_id',
            'source_revision',
            'source_review_fingerprint',
            'target_review_fingerprint',
            'host_registry_fingerprint',
            'host_access_fingerprint',
            'inventory_store_binding',
            'execution_environment_digest',
            'targets_fingerprint',
            'job_public_id',
            'attempt_nonce',
        )
    }
    if request is None or any(original_request.metadata_json[key] != value for key, value in scope.items()):
        raise _deny()
    original_decision = _original_row(requests._DECISION_TARGET, requests._DECISION_ACTION, binding)
    checker = authority.evidence.checker_id
    acknowledged = _timestamp(original_decision.metadata_json['acknowledged_at'])
    expected = requests._decision_record(request, checker, acknowledged)
    if (
        original_decision.actor_user_id != checker
        or original_decision.metadata_json != expected
        or not request.issued_at <= acknowledged <= consumed.consumed_at < request.expires_at
        or authority.evidence.authority_not_after > request.expires_at
    ):
        raise _deny()
    markers = controller._marker_rows(binding)
    record = controller._record(binding, consumed, authority)
    if (
        len(markers) != 1
        or markers[0].action != controller._ACTION
        or markers[0].actor_user_id != binding.actor_id
        or markers[0].target_id != binding.job_public_id
        or markers[0].metadata_json != {**record, 'record_fingerprint': payload_fingerprint(record)}
    ):
        raise _deny()
    del scope['source_revision']
    selector = {
        'operation': 'linux.remote_preflight.technical.v4',
        **scope,
        'checker_id': checker,
        'request_fingerprint': request.request_fingerprint,
        'acknowledgement_fingerprint': expected['acknowledgement_fingerprint'],
    }
    return selector, acknowledged


def verify_source_review_archive(wire, *, p, runtime_pins, roots, binding, authority, targets, consumed_at):
    """Historical correlation at the independently recorded consume time only.

    A successful check is not a current source/EE qualification or authority
    for a new attempt, Plan or execution. Requires the protected owner
    transaction and installed pins; there is no public caller or UI route.
    """
    try:
        row = _obj(wire, _FIELDS, limit=MAX_SOURCE_ARCHIVE_BYTES, schema=_SCHEMA)
        pins = qualify_combined_native_pins(p, runtime_pins, roots)
        if type(authority) is not controller.CombinedControllerAuthority:
            raise _deny()
        evidence = authority.evidence
        source = authority.source
        statement = binding.statement()
        if (
            pins is None
            or type(source) is not CombinedTechnicalSourceReview
            or source.execution_authorized is not False
            or source.mutation_authorized is not False
            or (source.revision, source.fingerprint, source.profile_blob, source.policy_blob)
            != (
                statement['source_revision'],
                statement['source_review_fingerprint'],
                statement['technical_profile_blob'],
                statement['technical_policy_blob'],
            )
            or authority.replacement_evidence is not None
            or (
                authority.result_root_key,
                authority.result_root_authority_ref,
                authority.reviewer_key,
                authority.reviewer_authority_ref,
            )
            != (pins.result_root_key, pins.result_root_ref, pins.reviewer_key, pins.reviewer_ref)
            or type(binding) is not CombinedTechnicalResultBinding
            or row['appointment_fingerprint'] != appointment_fingerprint(p)
            or p.connection_id != binding.connection_id
            or any(row[k] is not False for k in _FLAGS)
            or not all(_digest(row[k]) for k in ('observer_content_ref', 'native_measurement_ref'))
            or (evidence.observer_key, evidence.maker_key, evidence.checker_key)
            != (pins.observer_key, pins.maker_key, pins.checker_key)
            or (evidence.observer_authority_ref, evidence.maker_authority_ref, evidence.checker_authority_ref)
            != (pins.observer_ref, pins.maker_ref, pins.checker_ref)
        ):
            raise _deny()
        consumed = verify_combined_attempt_admission(
            binding=binding, targets=targets, evidence=evidence, consumed_at=consumed_at
        )
        selector, acknowledged = _historical_owner_readback(binding, authority, consumed)
        if canonical_statement(row['selector']) != canonical_statement(selector):
            raise _deny()
        measurement = json.loads(evidence.measurement_wire)['payload']
        measured_at = _timestamp(measurement['measured_at'])
        if (
            row['native_measurement_ref'] != measurement['native_measurement_ref']
            or not acknowledged <= measured_at <= consumed_at
        ):
            raise _deny()
        worker, ee = _registry(row['worker_registry']), _registry(row['ee_registry'])
        if (
            ee.release != selected_ee_release()
            or ee.release.manifest_digest != binding.ee_digest
            or any(
                not _qualified(record.release)
                or not _digest(record.evidence_ref)
                or not record.verified_at <= measured_at <= consumed_at < record.expires_at
                for record in (worker, ee)
            )
            or _worker_ref(selector, row['observer_content_ref'], row['native_measurement_ref'], worker, ee)
            != binding.worker_review_fingerprint
            or type(row['registry_proofs']) is not list
            or len(row['registry_proofs']) != 2
        ):
            raise _deny()
        observer = _proof(row['observer_proof'])
        proofs = tuple(_proof(value) for value in row['registry_proofs'])
        if len({observer.nonce, *(q.nonce for q in proofs)}) != 3 or not verify_role_proof(
            p,
            observer.statement,
            observer.signature,
            role='observer',
            operation='observe-worker-ee',
            content_ref=row['observer_content_ref'],
            nonce=observer.nonce,
            now=consumed_at,
        ):
            raise _deny()
        # Two registry statements must cover the two distinct original releases,
        # rather than accepting an unused statement or reusing a single proof.
        if registry_content_ref(worker) == registry_content_ref(ee):
            raise _deny()
        fresh = _timestamp(measurement['freshness_expires_at'])
        if fresh > min(worker.expires_at, ee.expires_at) or any(
            fresh > _timestamp(json.loads(q.statement)['expires_at']) for q in (observer, *proofs)
        ):
            raise _deny()
        for record in (worker, ee):
            if (
                sum(
                    verify_role_proof(
                        p,
                        proof.statement,
                        proof.signature,
                        role='provenance',
                        operation='verify-registry',
                        content_ref=registry_content_ref(record),
                        nonce=proof.nonce,
                        now=consumed_at,
                    )
                    for proof in proofs
                )
                != 1
            ):
                raise _deny()
        return HistoricalSourceReview(
            binding.job_public_id, binding.worker_review_fingerprint, sha256(wire).hexdigest()
        )
    except Exception:
        raise _deny() from None
