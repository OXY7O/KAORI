"""Stage one selected facts attempt and consume only its authenticated result.

Internal #4799 candidates; no live caller, task registration, broker, SSH or
authority to start a job. The owning transaction alone may commit.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Unpack
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import select, text

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.remote_facts_attempt_binding import (
    PreparedRemoteFactsAttempt,
    _claim_is_current,
    _prepare_remote_facts_attempt,
    _prepared_targets,
)
from app.infrastructure_automation.remote_facts_job_admission import _stage_remote_facts_job, _staged_parameters
from app.infrastructure_automation.remote_facts_preparation_context import _BoundFactsPreparation
from app.infrastructure_automation.remote_facts_worker_claim import (
    _consume_fingerprint,
    _qualify_job,
    _stage_remote_facts_worker_claim,
)
from app.infrastructure_automation.remote_preflight_source import (
    REMOTE_CANDIDATE_SHA,
    RemoteSourceReview,
    review_remote_source_candidate,
)
from app.infrastructure_automation.remote_result_attempt import RemoteResultAttempt
from app.infrastructure_automation.remote_result_key import _read_receipt
from app.infrastructure_automation.remote_result_stage import _stage_authenticated_result
from app.infrastructure_automation.remote_runtime_admission import (
    RemoteRuntimeAdmissionEvidence,
    _read_current_admission_and_preparation,
    _Scope,
)
from app.infrastructure_automation.remote_runtime_measurement import _digest, _time
from app.infrastructure_automation.remote_runtime_preparation import (
    RemoteRuntimePreparation,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from app.platform_operations.jobs.fingerprint import payload_fingerprint

_TARGET = 'automation_remote_facts_attempt_prepared'
_ACTION = 'automation.remote.facts_attempt_prepared'
_START_TARGET = 'automation_remote_facts_attempt_started'
_START_ACTION = 'automation.remote.facts_attempt_started'


@dataclass(frozen=True, slots=True, repr=False)
class _AttemptAuthority:
    evidence: RemoteRuntimeAdmissionEvidence
    preparation: RemoteRuntimePreparation
    source: RemoteSourceReview


@dataclass(slots=True, repr=False)
class _BoundOwnerAttempt:
    """Private single-use initial authority of a clean transaction owner.

    Only inert database staging may consume it. Every stage still requalifies
    the exact transitioned authority after its write; the owner separately
    verifies the final committed state. Never travels across a transaction.
    """

    session: object
    transaction: object
    savepoint: object
    scope: tuple[tuple[str, object], ...]
    source_path: str
    job_public_id: str
    authority: _AttemptAuthority
    consumed: bool = False

    @classmethod
    def _from_locked(cls, scope: _Scope, source_path: str, job_public_id: str, authority: _AttemptAuthority):
        session = db.session()
        if not session.in_transaction():
            raise ValueError('Owner attempt requires exact transaction')
        return cls(
            session,
            session.get_transaction(),
            session.get_nested_transaction(),
            tuple(sorted(scope.items())),
            source_path,
            job_public_id,
            authority,
        )

    def take(self, scope: _Scope, source_path: str, job_public_id: str, *, require_paired: bool):
        session = db.session()
        if (
            self.consumed
            or not require_paired
            or session is not self.session
            or not session.in_transaction()
            or session.get_transaction() is not self.transaction
            or session.get_nested_transaction() is not self.savepoint
            or session.new
            or session.dirty
            or session.deleted
            or tuple(sorted(scope.items())) != self.scope
            or source_path != self.source_path
            or job_public_id != self.job_public_id
            or not datetime.now(UTC) < self.authority.evidence.attempt_expires_at
            or (
                self.authority.evidence.attempt_authority is None
                and self.authority.evidence.expires_at > self.authority.preparation.expires_at
            )
            or self.authority.evidence.execution_authorized
            or self.authority.evidence.mutation_authorized
            or self.authority.evidence.runtime_activation_authorized
            or self.authority.source.execution_authorized
        ):
            return None
        self.consumed = True
        return self.authority


def _authority(scope: _Scope, source_path: str) -> _AttemptAuthority | None:
    current = _read_current_admission_and_preparation(scope)
    if current is None:
        return None
    evidence, preparation = current
    if (
        evidence is None
        or preparation is None
        or evidence.preparation_fingerprint != preparation.fingerprint
        or not datetime.now(UTC)
        < evidence.expires_at
        <= min(preparation.expires_at, preparation.measurement.expires_at)
    ):
        return None
    source = review_remote_source_candidate(source_path)
    if source.revision != REMOTE_CANDIDATE_SHA or source.execution_authorized is not False:
        return None
    return _AttemptAuthority(evidence, preparation, source)


def _lock_job(job_public_id: str) -> JobExecution | None:
    return db.session.execute(
        select(JobExecution)
        .where(JobExecution.public_id == job_public_id)
        .with_for_update(of=JobExecution)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _attempt_rows(job_public_id: str) -> list[AuditEvent]:
    return list(
        db.session.execute(
            select(AuditEvent)
            .where(AuditEvent.target_type == _TARGET, AuditEvent.target_id == job_public_id)
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        ).scalars()
    )


def _stage_remote_facts_attempt(
    *,
    job_public_id: str,
    claim_fingerprint: str,
    source_path: str,
    _bound: _BoundFactsPreparation | None = None,
    **scope: Unpack[_Scope],
) -> PreparedRemoteFactsAttempt | None:
    """Select only one nonce under the job lock; do not dispatch or start."""
    try:
        prepared = _prepare_remote_facts_attempt(
            job_public_id=job_public_id,
            claim_fingerprint=claim_fingerprint,
            source_path=source_path,
            **({'_bound': _bound} if _bound is not None else {}),
            **scope,
        )
        if prepared is None:
            return None
        job = _lock_job(job_public_id)
        if job is None or _attempt_rows(job_public_id):
            return None
        material = {
            'schema_version': 1,
            'status': 'attempt_prepared',
            'job_public_id': job_public_id,
            'claim_fingerprint': claim_fingerprint,
            'admission_fingerprint': prepared.admission_fingerprint,
            'staged_parameter_fingerprint': job.parameter_fingerprint,
            'attempt_parameter_fingerprint': prepared.binding.parameter_fingerprint,
            'recorded_at': datetime.now(UTC).isoformat(),
            'expires_at': prepared.expires_at.isoformat(),
            'execution_authorized': False,
        }
        session = db.session()
        with session.begin_nested():
            job.payload_json = prepared.attempt.parameters()
            job.parameter_fingerprint = prepared.binding.parameter_fingerprint
            job.progress_message = 'Attempt prepared; awaiting independent start'
            session.add(
                AuditEvent(
                    actor_user_id=scope['maker_id'],
                    target_type=_TARGET,
                    target_id=job_public_id,
                    action=_ACTION,
                    summary='One read-only result attempt prepared; job not started.',
                    metadata_json={**material, 'record_fingerprint': payload_fingerprint(material)},
                )
            )
            session.flush()
            if _bound is None:
                current = _authority(scope, source_path)
            else:
                evidence = _bound.read_admission(**scope)
                preparation = _bound.read_preparation(**scope)
                source = _bound.read_source(source_path, **scope)
                current = (
                    _AttemptAuthority(evidence, preparation, source)
                    if (evidence is not None and preparation is not None and source is not None)
                    else None
                )
            if (
                current is None
                or current.evidence.fingerprint != prepared.admission_fingerprint
                or current.evidence.attempt_expires_at != prepared.expires_at
                or current.source.fingerprint != prepared.attempt.source_review_fingerprint
                or current.preparation.fingerprint != prepared.attempt.target_review_fingerprint
                or current.preparation.measurement != prepared.measurement
                or _prepared_targets(current.preparation) != prepared.targets
            ):
                raise AutomationPilotDenied('Prepared attempt authority changed')
        return prepared
    except Exception:
        return None


def _stage_remote_facts_preparation(
    *,
    source_path: str,
    _bound_parent: _BoundFactsPreparation | None = None,
    _recheck: Callable[[_AttemptAuthority], bool] | None = None,
    **scope: Unpack[_Scope],
) -> PreparedRemoteFactsAttempt | None:
    """Prepare one canonical job, claim and result binding as a single unit.

    The deployment-owned caller must own a clean transaction and trusted
    source/worker/runtime context. No receipt, task ID, result key, transport
    authority or commit is supplied here. A denial of any later stage
    rolls back the entire preparation, including the one-use marker.
    """
    try:
        session = db.session()
        if (
            not session.in_transaction()
            or session.new
            or session.dirty
            or session.deleted
            or session.get_bind().dialect.name != 'postgresql'
            or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
        ):
            return None
        if _bound_parent is None and _recheck is None:
            initial = _authority(scope, source_path)
        elif type(_bound_parent) is _BoundFactsPreparation and _recheck is not None:
            evidence = _bound_parent.read_admission(**scope)
            preparation = _bound_parent.read_preparation(**scope)
            source = _bound_parent.read_source(source_path, **scope)
            initial = (
                _AttemptAuthority(evidence, preparation, source)
                if evidence is not None and preparation is not None and source is not None
                else None
            )
        else:
            return None
        if initial is None:
            return None
        with session.begin_nested():
            bound = _BoundFactsPreparation._from_locked(
                scope, source_path, initial.evidence, initial.preparation, initial.source
            )
            staged = _stage_remote_facts_job(_bound=bound, **scope)
            if staged is None or staged.expires_at != initial.evidence.attempt_expires_at:
                raise AutomationPilotDenied('Remote facts job preparation denied')
            claim = _stage_remote_facts_worker_claim(job_public_id=staged.job_public_id, _bound=bound, **scope)
            if claim is None or claim.job_public_id != staged.job_public_id or claim.expires_at != staged.expires_at:
                raise AutomationPilotDenied('Remote facts claim preparation denied')
            prepared = _stage_remote_facts_attempt(
                job_public_id=staged.job_public_id,
                claim_fingerprint=claim.fingerprint,
                source_path=source_path,
                _bound=bound,
                **scope,
            )
            if (
                prepared is None
                or prepared.binding.job_public_id != staged.job_public_id
                or prepared.admission_fingerprint != initial.evidence.fingerprint
                or prepared.expires_at != initial.evidence.attempt_expires_at
                or prepared.attempt.source_review_fingerprint != initial.source.fingerprint
                or prepared.attempt.worker_review_fingerprint != claim.fingerprint
                or prepared.attempt.target_review_fingerprint != initial.preparation.fingerprint
                or prepared.measurement != initial.preparation.measurement
                or prepared.targets != _prepared_targets(initial.preparation)
                or prepared.execution_authorized is not False
                or (not _recheck(initial) if _recheck is not None else _authority(scope, source_path) != initial)
                or datetime.now(UTC) >= prepared.expires_at
            ):
                raise AutomationPilotDenied('Remote facts preparation authority changed')
        return prepared
    except Exception:
        return None


def _attempt_from_ledger(
    job: JobExecution, scope: _Scope, authority: _AttemptAuthority, *, started: bool = True
) -> RemoteResultAttempt | None:
    rows = _attempt_rows(job.public_id)
    if len(rows) != 1 or rows[0].actor_user_id != scope['maker_id'] or rows[0].action != _ACTION:
        return None
    record = rows[0].metadata_json
    if not isinstance(record, dict):
        return None
    material = {key: val for key, val in record.items() if key != 'record_fingerprint'}
    recorded_at = _time(record.get('recorded_at'))
    claim, expiry = record.get('claim_fingerprint'), authority.evidence.attempt_expires_at
    began = job.started_at if started else datetime.now(UTC)
    if (
        record.get('record_fingerprint') != payload_fingerprint(material)
        or record.get('status') != 'attempt_prepared'
        or record.get('job_public_id') != job.public_id
        or record.get('admission_fingerprint') != authority.evidence.fingerprint
        or record.get('execution_authorized') is not False
        or record.get('expires_at') != expiry.isoformat()
        or job.expires_at != expiry
        or recorded_at is None
        or began is None
        or not job.queued_at <= recorded_at <= began <= datetime.now(UTC) < expiry
        or not isinstance(claim, str)
        or not _digest(claim)
        or not isinstance(job.payload_json, dict)
    ):
        return None
    consumption = _consume_fingerprint(scope, authority.evidence)
    if consumption is None:
        return None
    staged = payload_fingerprint(_staged_parameters(scope, authority.evidence, consumption))
    if record.get('staged_parameter_fingerprint') != staged or not _claim_is_current(
        job_public_id=job.public_id,
        scope=scope,
        claim_fingerprint=claim,
        admission_fingerprint=authority.evidence.fingerprint,
        consumption=consumption,
        parameter_fingerprint=staged,
        expires_at=expiry,
    ):
        return None
    nonce = job.payload_json.get('attempt_nonce')
    if not isinstance(nonce, str) or not _digest(nonce):
        return None
    attempt = RemoteResultAttempt(
        actor_id=scope['maker_id'],
        connection_id=scope['connection_id'],
        attempt_nonce=nonce,
        source_review_fingerprint=authority.source.fingerprint,
        worker_review_fingerprint=claim,
        target_review_fingerprint=authority.preparation.fingerprint,
        runtime_evidence_fingerprint=authority.preparation.measurement.fingerprint,
    )
    expected = attempt.binding(job.public_id).parameter_fingerprint
    if record.get('attempt_parameter_fingerprint') != expected or job.parameter_fingerprint != expected:
        return None
    return attempt


def _authority_for_attempt(
    scope: _Scope,
    source_path: str,
    job_public_id: str,
    *,
    require_paired: bool,
    expected_terminal_result: str | None = None,
) -> _AttemptAuthority | None:
    if not require_paired:
        return _authority(scope, source_path)
    # The paired reader imports the existing attempt primitives. Resolve only
    # here to keep the original source-only rehearsal independent.
    from app.infrastructure_automation.remote_paired_activation import _current_paired_remote_activation

    observed = _current_paired_remote_activation(
        job_public_id=job_public_id, source_path=source_path, expected_terminal_result=expected_terminal_result, **scope
    )
    return observed.authority if observed is not None else None


def _stage_claimed_remote_facts_result(
    *,
    job_public_id: str,
    task_id: str,
    source_path: str,
    wire: bytes,
    require_paired: bool = False,
    _bound_owner: _BoundOwnerAttempt | None = None,
    **scope: Unpack[_Scope],
) -> str | None:
    """Stage partial evidence only for an independently started exact attempt."""
    try:
        session = db.session()
        if (
            not session.in_transaction()
            or session.new
            or session.dirty
            or session.deleted
            or session.get_bind().dialect.name != 'postgresql'
            or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
        ):
            return None
        authority = (
            _bound_owner.take(scope, source_path, job_public_id, require_paired=require_paired)
            if type(_bound_owner) is _BoundOwnerAttempt
            else _authority_for_attempt(scope, source_path, job_public_id, require_paired=require_paired)
            if _bound_owner is None
            else None
        )
        if authority is None:
            return None
        job = _lock_job(job_public_id)
        if job is None or job.status != 'running' or job.celery_task_id != task_id:
            return None
        attempt = _attempt_from_ledger(job, scope, authority)
        if attempt is None:
            return None
        binding = attempt.binding(job.public_id)
        receipt = _read_receipt(
            binding,
            authority.preparation.measurement,
            now=datetime.now(UTC),
            _attempt_authority=authority.evidence.attempt_authority,
        )
        if not _matches_start_record(job, task_id, receipt.fingerprint):
            return None
        with session.begin_nested():
            result = _stage_authenticated_result(
                job_id=job.id,
                task_id=task_id,
                attempt=attempt,
                measurement=authority.preparation.measurement,
                targets=_prepared_targets(authority.preparation),
                wire=wire,
                _attempt_authority=authority.evidence.attempt_authority,
            )
            if (
                _authority_for_attempt(
                    scope, source_path, job_public_id, require_paired=require_paired, expected_terminal_result=result
                )
                != authority
                or _read_receipt(
                    binding,
                    authority.preparation.measurement,
                    now=datetime.now(UTC),
                    _attempt_authority=authority.evidence.attempt_authority,
                )
                != receipt
            ):
                raise AutomationPilotDenied('Facts result authority changed before commit')
        return result
    except Exception:
        return None


def _start_rows(public_id: str) -> list[AuditEvent]:
    return list(
        db.session.execute(
            select(AuditEvent)
            .where(AuditEvent.target_type == _START_TARGET, AuditEvent.target_id == public_id)
            .limit(2)
            .with_for_update(of=AuditEvent)
            .execution_options(populate_existing=True)
        ).scalars()
    )


def _matches_start_record(job: JobExecution, task_id: str, receipt_fingerprint: str) -> bool:
    rows = _start_rows(job.public_id)
    if len(rows) != 1 or rows[0].action != _START_ACTION or rows[0].actor_user_id != job.requested_by_user_id:
        return False
    data = rows[0].metadata_json
    return (
        isinstance(data, dict)
        and data.get('record_fingerprint')
        == payload_fingerprint({key: value for key, value in data.items() if key != 'record_fingerprint'})
        and data.get('job_public_id') == job.public_id
        and data.get('task_id') == task_id
        and data.get('attempt_parameter_fingerprint') == job.parameter_fingerprint
        and data.get('result_key_receipt_fingerprint') == receipt_fingerprint
        and job.started_at is not None
        and data.get('started_at') == job.started_at.astimezone(UTC).isoformat()
        and data.get('mutation_authorized') is False
    )


def _stage_remote_facts_started(
    *,
    job_public_id: str,
    task_id: str,
    source_path: str,
    proof: bytes,
    require_paired: bool = False,
    _bound_owner: _BoundOwnerAttempt | None = None,
    **scope: Unpack[_Scope],
) -> str | None:
    """Record one independently launched worker's start; no dispatch or I/O.

    The caller supplies trusted process identities and the task ID, never
    values taken from an untrusted message. The exact result key must prove
    possession for this job, attempt and task before the row can start.
    """
    try:
        session = db.session()
        if (
            str(UUID(job_public_id)) != job_public_id
            or str(UUID(task_id)) != task_id
            or type(proof) is not bytes
            or len(proof) != 64
            or not session.in_transaction()
            or session.new
            or session.dirty
            or session.deleted
            or session.get_bind().dialect.name != 'postgresql'
            or session.execute(text('SHOW transaction_isolation')).scalar_one() != 'read committed'
        ):
            return None
        authority = (
            _bound_owner.take(scope, source_path, job_public_id, require_paired=require_paired)
            if type(_bound_owner) is _BoundOwnerAttempt
            else _authority_for_attempt(scope, source_path, job_public_id, require_paired=require_paired)
            if _bound_owner is None
            else None
        )
        if authority is None:
            return None
        job = _lock_job(job_public_id)
        if job is None or not _qualify_job(job, scope, authority.evidence) or _start_rows(job_public_id):
            return None
        attempt = _attempt_from_ledger(job, scope, authority, started=False)
        if attempt is None or payload_fingerprint(job.payload_json) != job.parameter_fingerprint:
            return None
        binding = attempt.binding(job_public_id)
        started_at = datetime.now(UTC)
        receipt = _read_receipt(
            binding,
            authority.preparation.measurement,
            now=started_at,
            _attempt_authority=authority.evidence.attempt_authority,
        )
        statement = canonical_statement(
            {
                'schema': 'kaori.automation.remote_facts_start.v1',
                'binding': asdict(binding),
                'task_id': task_id,
                'result_key_receipt_fingerprint': receipt.fingerprint,
            }
        )
        Ed25519PublicKey.from_public_bytes(receipt.result_key).verify(proof, statement)
        data = {
            'schema_version': 1,
            'job_public_id': job_public_id,
            'task_id': task_id,
            'attempt_parameter_fingerprint': binding.parameter_fingerprint,
            'result_key_receipt_fingerprint': receipt.fingerprint,
            'started_at': started_at.isoformat(),
            'mutation_authorized': False,
        }
        fingerprint = payload_fingerprint(data)
        with session.begin_nested():
            job.status = 'running'
            job.celery_task_id = task_id
            job.attempt_count = 1
            job.started_at = started_at
            job.heartbeat_at = started_at
            job.progress_message = 'Isolated read-only worker start recorded'
            session.add(
                AuditEvent(
                    actor_user_id=scope['maker_id'],
                    target_type=_START_TARGET,
                    target_id=job_public_id,
                    action=_START_ACTION,
                    summary='Exact worker start recorded; no mutation authority.',
                    metadata_json={**data, 'record_fingerprint': fingerprint},
                )
            )
            session.flush()
            if (
                _authority_for_attempt(scope, source_path, job_public_id, require_paired=require_paired) != authority
                or _read_receipt(
                    binding,
                    authority.preparation.measurement,
                    now=datetime.now(UTC),
                    _attempt_authority=authority.evidence.attempt_authority,
                )
                != receipt
            ):
                raise AutomationPilotDenied('Worker start authority changed before commit')
        return fingerprint
    except Exception:
        return None
