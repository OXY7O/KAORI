"""Disposable PostgreSQL activation admission replay and rollback checks."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Barrier
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select

from app import create_app
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation import remote_facts_attempt_binding as binding_service
from app.infrastructure_automation import remote_facts_attempt_state as state_service
from app.infrastructure_automation import remote_facts_job_admission as job_service
from app.infrastructure_automation import remote_facts_worker_claim as claim_service
from app.infrastructure_automation import remote_result_key
from app.infrastructure_automation import remote_runtime_consumption as service
from app.infrastructure_automation.remote_activation_request import _ACTION, _TARGET
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, RemoteSourceReview
from app.infrastructure_automation.remote_result_handoff import verify_remote_result_handoff
from app.infrastructure_automation.remote_runtime_admission import RemoteRuntimeAdmissionEvidence
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence
from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimePreparation
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.audit import AuditEvent
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution
from app.models.user import User
from tests.integrations.test_remote_result_handoff_5555 import _TARGETS, _payload, _wire

_USE = 'automation_remote_runtime_admission_use'


@pytest.fixture
def prepared_use(monkeypatch):
    if os.getenv('KAORI_QA_POSTGRES_RUNTIME_ADMISSION') != '1':
        pytest.skip('Requires disposable PostgreSQL runtime admission fixture')
    app = create_app('testing')
    unique = uuid4().hex
    fingerprint = unique * 2
    with app.app_context():
        assert db.engine.dialect.name == 'postgresql'
        with db.session.begin():
            maker = User(username=f'maker-{unique}', email=f'maker-{unique}@example.invalid')
            checker = User(username=f'checker-{unique}', email=f'checker-{unique}@example.invalid')
            connection = IntegrationInstance(
                integration_type='configuration_automation',
                provider_key='ansible',
                adapter_key='ansible',
                name=f'qa-{unique}',
                enabled=False,
            )
            db.session.add_all([maker, checker, connection])
            db.session.flush()
            scope = {
                'connection_id': connection.id,
                'maker_id': maker.id,
                'checker_id': checker.id,
                'request_fingerprint': fingerprint,
                'worker_identity': 'automation@qa',
                'runtime_identity': 'container:qa',
            }
            db.session.add(
                AuditEvent(
                    actor_user_id=maker.id,
                    target_type=_TARGET,
                    target_id=str(connection.id),
                    action=_ACTION,
                    summary='Synthetic activation request',
                    metadata_json={'request_fingerprint': fingerprint},
                )
            )
    evidence = RemoteRuntimeAdmissionEvidence('c' * 64, 'd' * 64, datetime.now(UTC) + timedelta(seconds=45))
    monkeypatch.setattr(service, 'read_current_remote_runtime_admission', lambda **_: evidence)
    monkeypatch.setattr(job_service, 'read_current_remote_runtime_admission', lambda **_: evidence)
    return app, scope, evidence


@pytest.fixture(autouse=True)
def _synthetic_attempt_authority_boundary(monkeypatch):
    from app.infrastructure_automation import remote_facts_attempt_state as state_service
    from app.infrastructure_automation.remote_runtime_admission import read_current_remote_runtime_admission
    from app.infrastructure_automation.remote_runtime_preparation import resolve_current_runtime_preparation

    monkeypatch.setattr(
        state_service, 'read_current_remote_runtime_admission', read_current_remote_runtime_admission, raising=False
    )
    monkeypatch.setattr(
        state_service, 'resolve_current_runtime_preparation', resolve_current_runtime_preparation, raising=False
    )

    def read(scope):
        evidence = state_service.read_current_remote_runtime_admission(**scope)
        preparation = state_service.resolve_current_runtime_preparation(**scope)
        return (evidence, preparation) if evidence is not None and preparation is not None else None

    monkeypatch.setattr(state_service, '_read_current_admission_and_preparation', read)


def _audit(scope):
    return list(
        db.session.execute(
            select(AuditEvent).where(
                AuditEvent.target_type == _USE, AuditEvent.target_id == scope['request_fingerprint']
            )
        ).scalars()
    )


def test_commit_one_use_and_reject_replay(prepared_use):
    app, scope, evidence = prepared_use
    with app.app_context():
        with db.session.begin():
            token = service._stage_runtime_admission_use(**scope)
            assert token and len(token) == 64
        with db.session.begin():
            assert service._stage_runtime_admission_use(**scope) is None
            (event,) = _audit(scope)
            assert event.actor_user_id == scope['checker_id']
            assert event.metadata_json['admission_fingerprint'] == evidence.fingerprint
            assert event.metadata_json['consumption_fingerprint'] == token
            assert all(
                event.metadata_json[key] is False
                for key in ('runtime_activation_authorized', 'execution_authorized', 'mutation_authorized')
            )


def test_rollback_leaves_no_consumption(prepared_use):
    app, scope, _ = prepared_use
    with app.app_context():
        transaction = db.session.begin()
        assert service._stage_runtime_admission_use(**scope)
        transaction.rollback()
        with db.session.begin():
            assert _audit(scope) == []
            assert service._stage_runtime_admission_use(**scope)


def test_simultaneous_consumers_only_one_wins(prepared_use):
    app, scope, _ = prepared_use
    barrier = Barrier(2, timeout=5)

    def consume():
        with app.app_context(), db.session.begin():
            barrier.wait()
            return service._stage_runtime_admission_use(**scope)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [f.result(timeout=15) for f in [executor.submit(consume), executor.submit(consume)]]
    assert sum(result is not None for result in results) == 1
    with app.app_context(), db.session.begin():
        assert len(_audit(scope)) == 1


def test_revoked_during_readback_rolls_back_the_staged_audit(prepared_use, monkeypatch):
    app, scope, evidence = prepared_use
    replies = iter((evidence, evidence, None))
    monkeypatch.setattr(service, 'read_current_remote_runtime_admission', lambda **_: next(replies))
    with app.app_context(), db.session.begin():
        assert service._stage_runtime_admission_use(**scope) is None
        assert _audit(scope) == []


def test_foreign_request_and_expired_evidence_do_not_write(prepared_use, monkeypatch):
    app, scope, evidence = prepared_use
    with app.app_context(), db.session.begin():
        assert service._stage_runtime_admission_use(**{**scope, 'request_fingerprint': 'f' * 64}) is None
        monkeypatch.setattr(
            service,
            'read_current_remote_runtime_admission',
            lambda **_: replace(evidence, expires_at=datetime.now(UTC) - timedelta(seconds=1)),
        )
        assert service._stage_runtime_admission_use(**scope) is None
        assert _audit(scope) == []


def test_requires_caller_owned_transaction(prepared_use):
    app, scope, _ = prepared_use
    with app.app_context():
        assert service._stage_runtime_admission_use(**scope) is None


def _jobs(scope):
    return list(
        db.session.execute(
            select(JobExecution).where(JobExecution.integration_instance_id == scope['connection_id'])
        ).scalars()
    )


def test_job_and_admission_use_commit_together_without_dispatch(prepared_use):
    app, scope, _ = prepared_use
    with app.app_context():
        with db.session.begin():
            staged = job_service._stage_remote_facts_job(**scope)
            assert staged is not None
        with db.session.begin():
            (job,) = _jobs(scope)
            (event,) = _audit(scope)
            assert job.public_id == staged.job_public_id
            assert job.celery_task_id is None
            assert job.operation == 'automation_remote_preflight_facts'
            assert job.max_attempts == 1
            assert not db.session.get(IntegrationInstance, scope['connection_id']).enabled
            assert job.payload_json['dispatch_state'] == 'not_dispatched'
            assert job.payload_json['consumption_fingerprint'] == event.metadata_json['consumption_fingerprint']
            assert not job.payload_json['execution_authorized']
            assert job_service._stage_remote_facts_job(**scope) is None


def test_job_creation_failure_rolls_back_admission_use(prepared_use, monkeypatch):
    app, scope, _ = prepared_use

    def fail(_spec):
        raise RuntimeError('synthetic persistence failure')

    monkeypatch.setattr(job_service, 'stage_job_execution', fail)
    with app.app_context(), db.session.begin():
        assert job_service._stage_remote_facts_job(**scope) is None
        assert _audit(scope) == []
        assert _jobs(scope) == []


def test_revocation_after_job_staging_rolls_back_both_rows(prepared_use, monkeypatch):
    app, scope, evidence = prepared_use
    replies = iter((evidence, None))
    monkeypatch.setattr(job_service, 'read_current_remote_runtime_admission', lambda **_: next(replies))
    with app.app_context(), db.session.begin():
        assert job_service._stage_remote_facts_job(**scope) is None
        assert _audit(scope) == []
        assert _jobs(scope) == []


def test_parallel_job_admission_creates_one_canonical_job(prepared_use):
    app, scope, _ = prepared_use
    barrier = Barrier(2, timeout=5)

    def stage():
        with app.app_context(), db.session.begin():
            barrier.wait()
            return job_service._stage_remote_facts_job(**scope)

    with ThreadPoolExecutor(max_workers=2) as executor:
        work = [executor.submit(stage), executor.submit(stage)]
        assert sum(f.result(timeout=15) is not None for f in work) == 1
    with app.app_context(), db.session.begin():
        assert len(_jobs(scope)) == len(_audit(scope)) == 1


_CLAIM = 'automation_remote_facts_worker_claim'


def _claims(job_id):
    return list(
        db.session.execute(
            select(AuditEvent).where(AuditEvent.target_type == _CLAIM, AuditEvent.target_id == job_id)
        ).scalars()
    )


@pytest.fixture
def staged_claim_job(prepared_use, monkeypatch):
    app, scope, evidence = prepared_use
    with app.app_context(), db.session.begin():
        staged = job_service._stage_remote_facts_job(**scope)
        assert staged is not None
    monkeypatch.setattr(
        claim_service,
        'read_current_remote_runtime_admission',
        lambda **claimed_scope: evidence if claimed_scope == scope else None,
    )
    return app, scope, evidence, staged.job_public_id


def test_only_measured_worker_can_claim_once_without_dispatch(staged_claim_job):
    app, scope, _, job_id = staged_claim_job
    with app.app_context():
        with db.session.begin():
            wrong_scope = {**scope, 'worker_identity': 'automation@unknown'}
            assert claim_service._stage_remote_facts_worker_claim(job_public_id=job_id, **wrong_scope) is None
            claim = claim_service._stage_remote_facts_worker_claim(job_public_id=job_id, **scope)
            assert claim is not None and claim.job_public_id == job_id
            assert not claim.execution_authorized
        with db.session.begin():
            assert claim_service._stage_remote_facts_worker_claim(job_public_id=job_id, **scope) is None
            (event,) = _claims(job_id)
            (job,) = _jobs(scope)
            assert event.metadata_json['claim_fingerprint'] == claim.fingerprint
            assert not event.metadata_json['execution_authorized']
            assert job.celery_task_id is None and job.status == 'queued' and job.attempt_count == 0


@pytest.mark.parametrize('drift', ['payload', 'audit', 'status', 'expiry'])
def test_tampered_or_expired_job_cannot_be_claimed(staged_claim_job, drift):
    app, scope, _, job_id = staged_claim_job
    with app.app_context():
        with db.session.begin():
            (job,) = _jobs(scope)
            (event,) = _audit(scope)
            if drift == 'payload':
                job.payload_json = {**job.payload_json, 'dispatch_state': 'sent'}
            if drift == 'audit':
                event.metadata_json = {**event.metadata_json, 'admission_fingerprint': 'e' * 64}
            if drift == 'status':
                job.status = 'running'
            if drift == 'expiry':
                job.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        with db.session.begin():
            assert claim_service._stage_remote_facts_worker_claim(job_public_id=job_id, **scope) is None
            assert not _claims(job_id)


def test_claim_revocation_before_commit_rolls_back_marker(staged_claim_job, monkeypatch):
    app, scope, evidence, job_id = staged_claim_job
    reads = iter((evidence, evidence, None))
    monkeypatch.setattr(claim_service, 'read_current_remote_runtime_admission', lambda **_: next(reads))
    with app.app_context(), db.session.begin():
        assert claim_service._stage_remote_facts_worker_claim(job_public_id=job_id, **scope) is None
        assert not _claims(job_id)


def test_parallel_claims_have_one_winner(staged_claim_job):
    app, scope, _, job_id = staged_claim_job
    barrier = Barrier(2, timeout=5)

    def claim():
        with app.app_context(), db.session.begin():
            barrier.wait()
            return claim_service._stage_remote_facts_worker_claim(job_public_id=job_id, **scope)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [executor.submit(claim), executor.submit(claim)]
        assert sum(f.result(timeout=15) is not None for f in results) == 1
    with app.app_context(), db.session.begin():
        assert len(_claims(job_id)) == 1


@pytest.fixture
def claimed_binding_job(staged_claim_job, monkeypatch):
    app, scope, evidence, job_id = staged_claim_job
    with app.app_context(), db.session.begin():
        claim = claim_service._stage_remote_facts_worker_claim(job_public_id=job_id, **scope)
        assert claim is not None
    now = datetime.now(UTC)
    measurement = RuntimeMeasurementEvidence('1' * 64, now - timedelta(seconds=1), evidence.expires_at)
    prepared = RemoteRuntimePreparation(evidence.preparation_fingerprint, _TARGETS, measurement, evidence.expires_at)
    source = RemoteSourceReview(REMOTE_CANDIDATE_SHA, '2' * 64)
    monkeypatch.setattr(
        binding_service,
        'resolve_current_runtime_preparation',
        lambda **received: prepared if received == scope else None,
    )
    monkeypatch.setattr(binding_service, 'review_remote_source_candidate', lambda _: source)
    monkeypatch.setattr(
        binding_service,
        'read_current_remote_runtime_admission',
        lambda **received: evidence if received == scope else None,
    )
    return app, scope, prepared, claim, source


def _prepare_attempt(scope, claim):
    return binding_service._prepare_remote_facts_attempt(
        job_public_id=claim.job_public_id, claim_fingerprint=claim.fingerprint, source_path='/synthetic-source', **scope
    )


def test_exact_claim_prepares_result_binding_and_rejects_foreign_job_or_nonce(claimed_binding_job):
    app, scope, prepared, claim, source = claimed_binding_job
    with app.app_context(), db.session.begin():
        bound = _prepare_attempt(scope, claim)
        assert bound is not None
        assert bound.binding.job_public_id == claim.job_public_id
        assert bound.binding.source_review_fingerprint == source.fingerprint
        assert bound.binding.worker_review_fingerprint == claim.fingerprint
        assert bound.binding.target_review_fingerprint == prepared.fingerprint
        assert bound.binding.runtime_evidence_fingerprint == prepared.measurement.fingerprint
        assert bound.targets == _TARGETS
        key = Ed25519PrivateKey.generate()
        now = datetime.now(UTC)
        payload = _payload()
        payload.update(
            binding=asdict(bound.binding),
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=15)).isoformat(),
        )
        kwargs = {
            'targets': bound.targets,
            'verification_key': key.public_key(),
            'not_before': now,
            'not_after': bound.expires_at,
            'now': now,
        }
        wire = _wire(key, payload)
        assert not verify_remote_result_handoff(wire, binding=bound.binding, **kwargs).execution_authorized
        for foreign in (
            replace(bound.binding, job_public_id=str(uuid4())),
            replace(bound.binding, attempt_nonce='e' * 64),
        ):
            with pytest.raises(AutomationPilotDenied):
                verify_remote_result_handoff(wire, binding=foreign, **kwargs)
        (job,) = _jobs(scope)
        assert job.status == 'queued' and job.celery_task_id is None


@pytest.mark.parametrize('drift', ['claim', 'job', 'source', 'preparation'])
def test_changed_authority_cannot_prepare_an_attempt(claimed_binding_job, monkeypatch, drift):
    app, scope, prepared, claim, source = claimed_binding_job
    if drift == 'claim':
        claim = replace(claim, fingerprint='f' * 64)
    if drift == 'job':
        claim = replace(claim, job_public_id=str(uuid4()))
    if drift == 'source':
        monkeypatch.setattr(
            binding_service, 'review_remote_source_candidate', lambda _: replace(source, revision='0' * 40)
        )
    if drift == 'preparation':
        states = iter((prepared, replace(prepared, fingerprint='f' * 64)))
        monkeypatch.setattr(binding_service, 'resolve_current_runtime_preparation', lambda **_: next(states))
    with app.app_context(), db.session.begin():
        assert _prepare_attempt(scope, claim) is None


_ATTEMPT = 'automation_remote_facts_attempt_prepared'


@pytest.fixture
def persisted_context(claimed_binding_job, monkeypatch):
    app, scope, prepared, claim, source = claimed_binding_job
    monkeypatch.setattr(
        state_service, 'resolve_current_runtime_preparation', binding_service.resolve_current_runtime_preparation
    )
    monkeypatch.setattr(state_service, 'review_remote_source_candidate', binding_service.review_remote_source_candidate)
    monkeypatch.setattr(
        state_service, 'read_current_remote_runtime_admission', binding_service.read_current_remote_runtime_admission
    )
    return app, scope, prepared, claim, source


def _persist(scope, claim):
    return state_service._stage_remote_facts_attempt(
        job_public_id=claim.job_public_id, claim_fingerprint=claim.fingerprint, source_path='/synthetic', **scope
    )


def _attempt_audit(job_id):
    return list(
        db.session.execute(
            select(AuditEvent).where(AuditEvent.target_type == _ATTEMPT, AuditEvent.target_id == job_id)
        ).scalars()
    )


def test_persisted_attempt_is_exact_one_time_and_does_not_start_job(persisted_context):
    app, scope, _, claim, _ = persisted_context
    with app.app_context():
        with db.session.begin():
            stored = _persist(scope, claim)
            assert stored is not None
        with db.session.begin():
            assert _persist(scope, claim) is None
            (job,) = _jobs(scope)
            (audit,) = _attempt_audit(claim.job_public_id)
            assert job.payload_json == stored.attempt.parameters()
            assert job.parameter_fingerprint == stored.binding.parameter_fingerprint
            assert audit.metadata_json['claim_fingerprint'] == claim.fingerprint
            assert job.status == 'queued' and job.celery_task_id is None and job.attempt_count == 0


def test_failed_final_receipt_revalidation_rolls_back_job_and_audit(persisted_context, monkeypatch):
    app, scope, _, claim, _ = persisted_context
    monkeypatch.setattr(state_service, 'read_current_remote_runtime_admission', lambda **_: None)
    with app.app_context(), db.session.begin():
        assert _persist(scope, claim) is None
        (job,) = _jobs(scope)
        assert job.payload_json['dispatch_state'] == 'not_dispatched'
        assert _attempt_audit(claim.job_public_id) == []


def _make_start_key(monkeypatch, stored):
    root = Ed25519PrivateKey.generate()
    worker = Ed25519PrivateKey.generate()
    selector = asdict(stored.binding)
    file_name = 'result-key-' + sha256(canonical_statement(selector)).hexdigest() + '.json'
    now = datetime.now(UTC)
    receipt = {
        'schema': 'kaori.automation.remote_result_key.v1',
        'state': 'active',
        'binding': selector,
        'public_key': worker.public_key().public_bytes_raw().hex(),
        'issued_at': now.isoformat(),
        'expires_at': (now + timedelta(seconds=20)).isoformat(),
    }
    wire = _wire(root, receipt)
    files = {'runtime-root.pub': root.public_key().public_bytes_raw().hex().encode(), file_name: wire}
    monkeypatch.setattr(remote_result_key, 'read_authority_file', lambda _dir, name: files.get(name))
    return worker, selector, sha256(wire).hexdigest(), files


def _start(scope, claim, task_id, worker, selector, receipt_fingerprint, *, signed_task_id=None):
    proof = worker.sign(
        canonical_statement(
            {
                'schema': 'kaori.automation.remote_facts_start.v1',
                'binding': selector,
                'task_id': signed_task_id or task_id,
                'result_key_receipt_fingerprint': receipt_fingerprint,
            }
        )
    )
    return state_service._stage_remote_facts_started(
        job_public_id=claim.job_public_id, task_id=task_id, source_path='/synthetic', proof=proof, **scope
    )


@pytest.fixture
def ready_to_start(persisted_context, monkeypatch):
    app, scope, prepared, claim, _ = persisted_context
    with app.app_context(), db.session.begin():
        stored = _persist(scope, claim)
        assert stored is not None
    worker, selector, receipt_fingerprint, files = _make_start_key(monkeypatch, stored)
    return app, scope, claim, worker, selector, receipt_fingerprint, files


def test_start_requires_possession_of_exact_result_key_and_only_starts_once(ready_to_start):
    app, scope, claim, worker, selector, receipt, _ = ready_to_start
    task_id = str(uuid4())
    with app.app_context():
        with db.session.begin():
            assert _start(scope, claim, task_id, Ed25519PrivateKey.generate(), selector, receipt) is None
            assert _start(scope, claim, task_id, worker, selector, receipt, signed_task_id=str(uuid4())) is None
            assert _start(scope, claim, task_id, worker, selector, receipt) is not None
        with db.session.begin():
            assert _start(scope, claim, task_id, worker, selector, receipt) is None
            (job,) = _jobs(scope)
            assert job.status == 'running' and job.celery_task_id == task_id and job.attempt_count == 1


def test_start_denies_absent_or_revoked_result_key_without_state_change(ready_to_start):
    app, scope, claim, worker, selector, receipt, files = ready_to_start
    files.clear()
    with app.app_context(), db.session.begin():
        assert _start(scope, claim, str(uuid4()), worker, selector, receipt) is None
        (job,) = _jobs(scope)
        assert job.status == 'queued' and job.celery_task_id is None and job.attempt_count == 0


def test_start_without_current_worker_authority_denies(ready_to_start):
    app, scope, claim, worker, selector, receipt, _ = ready_to_start
    with app.app_context(), db.session.begin():
        assert (
            _start({**scope, 'worker_identity': 'wrong-worker'}, claim, str(uuid4()), worker, selector, receipt) is None
        )
        (job,) = _jobs(scope)
        assert job.status == 'queued' and job.celery_task_id is None


@pytest.fixture
def synthetic_started_attempt(ready_to_start):
    app, scope, claim, worker, selector, receipt, _ = ready_to_start
    task_id = str(uuid4())
    with app.app_context(), db.session.begin():
        assert _start(scope, claim, task_id, worker, selector, receipt) is not None
    now = datetime.now(UTC)
    payload = {
        **_payload(),
        'binding': selector,
        'issued_at': now.isoformat(),
        'expires_at': (now + timedelta(seconds=10)).isoformat(),
    }
    return app, scope, claim, task_id, worker, payload


def _intake(scope, claim, task_id, wire):
    return state_service._stage_claimed_remote_facts_result(
        job_public_id=claim.job_public_id, task_id=task_id, source_path='/synthetic', wire=wire, **scope
    )


def test_persisted_worker_result_can_be_consumed_once_as_partial_evidence(synthetic_started_attempt):
    app, scope, claim, task_id, worker, payload = synthetic_started_attempt
    wire = _wire(worker, payload)
    with app.app_context():
        with db.session.begin():
            assert _intake(scope, claim, task_id, wire)
        with db.session.begin():
            assert _intake(scope, claim, task_id, wire) is None
            (job,) = _jobs(scope)
            assert job.status == 'partially_succeeded'
            assert job.result_summary_json['full_preflight_verified'] is False
            assert job.result_summary_json['execution_authorized'] is False


@pytest.mark.parametrize('drift', ['foreign-job', 'nonce', 'task-id', 'source', 'revoked'])
def test_result_intake_drift_leaves_running_job_unchanged(synthetic_started_attempt, monkeypatch, drift):
    app, scope, claim, task_id, worker, payload = synthetic_started_attempt
    if drift == 'foreign-job':
        payload['binding']['job_public_id'] = str(uuid4())
    if drift == 'nonce':
        payload['binding']['attempt_nonce'] = '0' * 64
    if drift == 'task-id':
        task_id = str(uuid4())
    if drift == 'source':
        monkeypatch.setattr(
            state_service, 'review_remote_source_candidate', lambda _: RemoteSourceReview('0' * 40, 'e' * 64)
        )
    if drift == 'revoked':
        monkeypatch.setattr(state_service, 'read_current_remote_runtime_admission', lambda **_: None)
    with app.app_context(), db.session.begin():
        assert _intake(scope, claim, task_id, _wire(worker, payload)) is None
        (job,) = _jobs(scope)
        assert job.status == 'running' and job.result_summary_json is None


def test_revocation_after_result_staging_rolls_back_partial_result(synthetic_started_attempt, monkeypatch):
    app, scope, claim, task_id, worker, payload = synthetic_started_attempt
    original = state_service.read_current_remote_runtime_admission
    reads = iter((original(**scope), None))
    monkeypatch.setattr(state_service, 'read_current_remote_runtime_admission', lambda **_: next(reads))
    with app.app_context(), db.session.begin():
        assert _intake(scope, claim, task_id, _wire(worker, payload)) is None
        (job,) = _jobs(scope)
        assert job.status == 'running' and job.result_summary_json is None


@pytest.fixture
def atomic_preparation_context(prepared_use, monkeypatch):
    app, scope, evidence = prepared_use
    now = datetime.now(UTC)
    measurement = RuntimeMeasurementEvidence('1' * 64, now - timedelta(seconds=1), evidence.expires_at)
    preparation = RemoteRuntimePreparation(evidence.preparation_fingerprint, _TARGETS, measurement, evidence.expires_at)
    source = RemoteSourceReview(REMOTE_CANDIDATE_SHA, '2' * 64)
    for module in (claim_service, binding_service, state_service):
        monkeypatch.setattr(
            module,
            'read_current_remote_runtime_admission',
            lambda **received: evidence if received == scope else None,
        )
    for module in (binding_service, state_service):
        monkeypatch.setattr(
            module,
            'resolve_current_runtime_preparation',
            lambda **received: preparation if received == scope else None,
        )
        monkeypatch.setattr(module, 'review_remote_source_candidate', lambda _: source)
    return app, scope, evidence


def test_atomic_preparation_commits_exact_attempt_without_dispatch(atomic_preparation_context):
    app, scope, evidence = atomic_preparation_context
    with app.app_context():
        with db.session.begin():
            prepared = state_service._stage_remote_facts_preparation(source_path='/synthetic', **scope)
            assert prepared is not None
        with db.session.begin():
            (job,) = _jobs(scope)
            assert job.public_id == prepared.binding.job_public_id
            assert job.expires_at == evidence.expires_at
            assert job.payload_json == prepared.attempt.parameters()
            assert job.parameter_fingerprint == prepared.binding.parameter_fingerprint
            assert job.status == 'queued' and job.celery_task_id is None and job.attempt_count == 0
            assert len(_audit(scope)) == 1
            assert len(_claims(job.public_id)) == 1
            assert len(_attempt_audit(job.public_id)) == 1
            assert state_service._stage_remote_facts_preparation(source_path='/synthetic', **scope) is None
            assert not db.session.get(IntegrationInstance, scope['connection_id']).enabled


@pytest.mark.parametrize('failure', ['claim', 'attempt', 'final_authority'])
def test_atomic_preparation_rolls_back_all_records(atomic_preparation_context, monkeypatch, failure):
    app, scope, _ = atomic_preparation_context
    if failure == 'claim':
        monkeypatch.setattr(state_service, '_stage_remote_facts_worker_claim', lambda **_: None)
    elif failure == 'attempt':
        monkeypatch.setattr(state_service, '_stage_remote_facts_attempt', lambda **_: None)
    else:
        original = state_service._authority
        calls = 0

        def authority(received, source_path):
            nonlocal calls
            calls += 1
            return original(received, source_path) if calls == 1 else None

        monkeypatch.setattr(state_service, '_authority', authority)
    with app.app_context(), db.session.begin():
        assert state_service._stage_remote_facts_preparation(source_path='/synthetic', **scope) is None
        assert _audit(scope) == []
        assert _jobs(scope) == []
        for target_type in (claim_service._CLAIM_TARGET, state_service._TARGET):
            assert (
                db.session.execute(
                    select(AuditEvent.id).where(
                        AuditEvent.target_type == target_type,
                        AuditEvent.actor_user_id == scope['maker_id'],
                    )
                ).first()
                is None
            )


def test_atomic_preparation_requires_transaction(atomic_preparation_context):
    app, scope, _ = atomic_preparation_context
    with app.app_context():
        assert state_service._stage_remote_facts_preparation(source_path='/synthetic', **scope) is None


@pytest.mark.parametrize('failure', ['none', 'expiry_before_start', 'revocation_before_result'])
def test_full_synthetic_remote_facts_rehearsal_rolls_back_every_stage(atomic_preparation_context, monkeypatch, failure):
    """A complete synthetic lifecycle is not dispatch or durable admission."""
    from types import SimpleNamespace

    app, scope, evidence = atomic_preparation_context
    with app.app_context():
        transaction = db.session.begin()
        try:
            stored = state_service._stage_remote_facts_preparation(source_path='/synthetic', **scope)
            assert stored is not None
            job_id = stored.binding.job_public_id
            claim = SimpleNamespace(job_public_id=job_id)
            (job,) = _jobs(scope)
            assert job.status == 'queued' and job.celery_task_id is None and job.attempt_count == 0
            assert len(_audit(scope)) == len(_claims(job_id)) == len(_attempt_audit(job_id)) == 1

            worker, selector, receipt, _ = _make_start_key(monkeypatch, stored)
            task_id = str(uuid4())
            assert _start(scope, claim, task_id, Ed25519PrivateKey.generate(), selector, receipt) is None
            if failure == 'expiry_before_start':
                monkeypatch.setattr(
                    state_service,
                    'read_current_remote_runtime_admission',
                    lambda **_: replace(evidence, expires_at=datetime.now(UTC) - timedelta(seconds=1)),
                )
                assert _start(scope, claim, task_id, worker, selector, receipt) is None
                (job,) = _jobs(scope)
                assert job.status == 'queued' and job.attempt_count == 0 and job.celery_task_id is None
            else:
                assert _start(scope, claim, task_id, worker, selector, receipt) is not None
                assert _start(scope, claim, task_id, worker, selector, receipt) is None
                (job,) = _jobs(scope)
                assert job.status == 'running' and job.attempt_count == 1 and job.celery_task_id == task_id

                now = datetime.now(UTC)
                payload = {
                    **_payload(),
                    'binding': selector,
                    'issued_at': now.isoformat(),
                    'expires_at': (now + timedelta(seconds=10)).isoformat(),
                }
                wire = _wire(worker, payload)
                assert _intake(scope, claim, str(uuid4()), wire) is None
                if failure == 'revocation_before_result':
                    monkeypatch.setattr(state_service, 'read_current_remote_runtime_admission', lambda **_: None)
                    assert _intake(scope, claim, task_id, wire) is None
                    (job,) = _jobs(scope)
                    assert job.status == 'running' and job.result_summary_json is None
                else:
                    assert _intake(scope, claim, task_id, wire)
                    assert _intake(scope, claim, task_id, wire) is None
                    (job,) = _jobs(scope)
                    assert job.status == 'partially_succeeded'
                    assert job.result_summary_json['full_preflight_verified'] is False
                    assert job.result_summary_json['execution_authorized'] is False
            assert not db.session.get(IntegrationInstance, scope['connection_id']).enabled
        finally:
            transaction.rollback()

        with db.session.begin():
            assert _jobs(scope) == [] and _audit(scope) == []
            assert _claims(job_id) == [] and _attempt_audit(job_id) == []
            assert (
                db.session.execute(
                    select(AuditEvent.id).where(
                        AuditEvent.actor_user_id == scope['maker_id'],
                        AuditEvent.target_type != _TARGET,
                    )
                ).first()
                is None
            )
            assert not db.session.get(IntegrationInstance, scope['connection_id']).enabled


@pytest.mark.parametrize(
    'failure',
    [
        'none',
        'missing_transition',
        'target_changed',
        'late_admission',
        'late_replacement_readback',
        'different_authority',
        'same_issuer',
        'shorter_transition',
        'source_changed',
        'post_target_drift',
        'post_checkpoint_drift',
        'post_receipt_drift',
        'local_failure',
        'material_use',
        'late_material',
        'owner_success',
        'owner_failure',
        'owner_unverified',
        'owner_prewarm',
        'owner_connected_parent',
    ],
)
def test_paired_receipt_consumption_keeps_job_and_replacement_atomic(atomic_preparation_context, monkeypatch, failure):
    from app.infrastructure_automation import remote_activation_request as activation
    from app.infrastructure_automation import remote_paired_activation as paired
    from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
    from app.infrastructure_automation.remote_credential_admission import (
        _CONSUMPTION_TARGET,
        TransitionAdmissionReceipt,
        _TransitionMeasurementSnapshot,
    )
    from app.infrastructure_automation.remote_credential_readback import _ReplacementReadback
    from app.infrastructure_automation.remote_credential_transition import (
        RemoteCredentialTransitionReview,
        _ReplacementMember,
    )
    from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent
    from app.infrastructure_automation.remote_runtime_measurement import _selector as measurement_selector

    app, scope, evidence = atomic_preparation_context
    scope['runtime_identity'] = '8' * 64
    now = datetime.now(UTC)
    prep = state_service.resolve_current_runtime_preparation(**scope)
    expiry = evidence.expires_at
    intent = SourceOnlyActivationIntent(
        scope['connection_id'],
        scope['maker_id'],
        SOURCE_CANDIDATE_SHA,
        'sha256:' + '3' * 64,
        '4' * 64,
        '5' * 64,
        '6' * 64,
        expiry,
    )
    request = activation._record(intent, issued_at=now - timedelta(seconds=2), expires_at=expiry)
    ack = activation._ack_record(request, checker_id=scope['checker_id'], acknowledged_at=now - timedelta(seconds=1))
    with app.app_context(), db.session.begin():
        row = activation._latest_request(scope['connection_id'])
        row.metadata_json = request
        db.session.add(
            AuditEvent(
                actor_user_id=scope['checker_id'],
                target_type=activation._ACK_TARGET,
                target_id=str(scope['connection_id']),
                action=activation._ACK_ACTION,
                summary='Synthetic acknowledgement',
                metadata_json=ack,
            )
        )
    scope['request_fingerprint'] = request['request_fingerprint']
    prep = replace(
        prep,
        fingerprint=sha256(
            canonical_statement(
                {
                    'schema': 'kaori.automation.remote_runtime_preparation.v1',
                    'request_fingerprint': scope['request_fingerprint'],
                    'acknowledgement_fingerprint': ack['acknowledgement_fingerprint'],
                    'source_only_access_fingerprint': request['access_fingerprint'],
                    'measurement_fingerprint': prep.measurement.fingerprint,
                    'targets': [asdict(target) for target in prep.targets],
                }
            )
        ).hexdigest(),
    )
    for module in (binding_service, state_service):
        monkeypatch.setattr(module, 'resolve_current_runtime_preparation', lambda **_: prep)
    evidence = replace(evidence, preparation_fingerprint=prep.fingerprint)
    review = RemoteCredentialTransitionReview(
        'a' * 64,
        prep.fingerprint,
        tuple(
            _ReplacementMember(
                target.asset_id, int(target.alias[6:]), f'local-{i}', 2, f'remote-{i}', 1, str(i + 1) * 64, expiry
            )
            for i, target in enumerate(prep.targets)
        ),
        expiry,
    )
    review = replace(
        review,
        fingerprint=sha256(
            canonical_statement(
                {
                    'schema': 'kaori.automation.remote_credential_transition_review.v1',
                    'preparation_fingerprint': prep.fingerprint,
                    'members': [member.fingerprint for member in review.members],
                    'expires_at': review.expires_at.isoformat(),
                }
            )
        ).hexdigest(),
    )
    snapshot = _TransitionMeasurementSnapshot(
        canonical_statement(request),
        canonical_statement(ack),
        canonical_statement(measurement_selector(request, ack, **scope)),
        prep.measurement,
        scope['connection_id'],
        scope['maker_id'],
        scope['checker_id'],
        now,
        expiry,
    )
    evidence = replace(
        evidence, issuer_id=scope['checker_id'] + 10000, source_acceptance_ref='8' * 64, target_authority_ref='7' * 64
    )
    for module in (service, job_service, claim_service, binding_service, state_service):
        monkeypatch.setattr(module, 'read_current_remote_runtime_admission', lambda **_: evidence)
    transition = TransitionAdmissionReceipt(
        'b' * 64,
        now - timedelta(seconds=1),
        expiry if failure != 'shorter_transition' else expiry - timedelta(seconds=1),
        issuer_id=evidence.issuer_id if failure == 'same_issuer' else evidence.issuer_id + 1,
        source_acceptance_ref='6' * 64 if failure == 'different_authority' else evidence.source_acceptance_ref,
        target_authority_ref=evidence.target_authority_ref,
    )
    source = RemoteSourceReview(REMOTE_CANDIDATE_SHA, '2' * 64)
    source_reads = []

    def source_reader(_):
        source_reads.append(1)
        return (
            RemoteSourceReview(REMOTE_CANDIDATE_SHA, '3' * 64)
            if failure == 'source_changed' and len(source_reads) > 1
            else source
        )

    monkeypatch.setattr(paired, 'review_remote_source_candidate', source_reader)
    readback = _ReplacementReadback('f' * 64, expiry)
    monkeypatch.setattr(
        paired,
        '_read_paired_predecessors',
        lambda _: (
            None
            if failure == 'missing_transition'
            else paired._PairedPredecessors(None, prep, review, evidence, transition, snapshot)
        ),
    )
    monkeypatch.setattr(
        paired,
        '_recheck_paired_predecessors',
        lambda scope, expected: paired._read_paired_predecessors(scope) == expected,
    )
    monkeypatch.setattr(paired, '_transition_measurement_current', lambda _: True)
    monkeypatch.setattr(paired, 'lock_explicit_permissions', lambda *_: True)
    monkeypatch.setattr(activation, '_runtime_super_checker', lambda _: True)
    monkeypatch.setattr(
        paired, 'read_transition_admission', lambda *_, **__: None if failure == 'missing_transition' else transition
    )
    replacement_reads = []

    def replacement_reader(**_):
        replacement_reads.append(1)
        return None if failure == 'late_replacement_readback' and len(replacement_reads) > 1 else readback

    monkeypatch.setattr(paired, '_review_replacement_readback', replacement_reader)
    monkeypatch.setattr(
        paired, '_review_replaced_target', lambda **_: None if failure == 'target_changed' else '9' * 64
    )
    monkeypatch.setattr(
        paired,
        '_read_bound_runtime_admission',
        lambda *_, **kw: (
            None
            if failure == 'late_admission'
            or ((kw.get('_validate') is not None and not kw['_validate'](evidence)) or not kw['current']())
            else evidence
        ),
    )

    # Simulate replacement writes with a real transactional audit row; the
    # six-revision writer is separately covered by PostgreSQL rehearsal.
    def replacement_write(_session, _review, maker_id, checker_id, now):
        db.session.add(
            AuditEvent(
                actor_user_id=checker_id,
                target_type='qa_replacement',
                target_id=scope['request_fingerprint'],
                action='qa.replacement',
                summary='Synthetic replacement write',
            )
        )
        db.session.flush()

    monkeypatch.setattr(paired, '_stage_replacement_revisions_and_audit', replacement_write)
    if failure.startswith('owner_'):
        _exercise_transaction_owner(
            app, scope, evidence, intent, request, ack, prep, review, transition, monkeypatch, failure
        )
        return
    with app.app_context(), db.session.begin():
        checkpoint = paired._stage_paired_runtime_activation(source_path='/synthetic', **scope)
        rows = (
            db.session.execute(
                select(AuditEvent).where(
                    AuditEvent.target_id == scope['request_fingerprint'],
                    AuditEvent.target_type.in_((paired._TARGET, _CONSUMPTION_TARGET, 'qa_replacement')),
                )
            )
            .scalars()
            .all()
        )
        if failure in (
            'none',
            'post_target_drift',
            'post_checkpoint_drift',
            'post_receipt_drift',
            'local_failure',
            'material_use',
            'late_material',
        ):
            assert checkpoint is not None
            assert len(rows) == 3
            assert checkpoint.target_fingerprint == '9' * 64
            assert checkpoint.execution_authorized is False
            assert checkpoint.mutation_authorized is False
            (job,) = _jobs(scope)
            assert job.public_id == checkpoint.job_public_id and job.celery_task_id is None
            assert job.status == 'queued'
            assert paired._stage_paired_runtime_activation(source_path='/synthetic', **scope) is None
        else:
            assert checkpoint is None
            assert rows == [] and _jobs(scope) == [] and _audit(scope) == []
        assert not db.session.get(IntegrationInstance, scope['connection_id']).enabled

    if failure in (
        'none',
        'post_target_drift',
        'post_checkpoint_drift',
        'post_receipt_drift',
        'local_failure',
        'material_use',
        'late_material',
    ):
        with app.app_context(), db.session.begin():
            if failure == 'post_target_drift':
                monkeypatch.setattr(paired, '_review_replaced_target', lambda **_: '0' * 64)
            if failure == 'post_receipt_drift':
                monkeypatch.setattr(paired, 'read_transition_admission', lambda *_, **__: None)
            if failure == 'post_checkpoint_drift':
                event = db.session.execute(
                    select(AuditEvent).where(
                        AuditEvent.target_type == paired._TARGET, AuditEvent.target_id == scope['request_fingerprint']
                    )
                ).scalar_one()
                event.metadata_json = {**event.metadata_json, 'target_fingerprint': '0' * 64}
                db.session.flush()
            observed = paired._current_paired_remote_activation(
                job_public_id=checkpoint.job_public_id, source_path='/synthetic', **scope
            )
            if failure in ('none', 'local_failure', 'material_use', 'late_material'):
                assert observed is not None and observed.checkpoint == checkpoint
                assert observed.authority.preparation == prep
                from app.bootstrap.result_key_operator import _project
                from tests.unit.test_worker_authority_principals_6460 import fixture

                p, keys = fixture()
                p = replace(p, connection_id=scope['connection_id'])
                task_id_for_context = str(uuid4())
                result_scope = {k: scope[k] for k in ('request_fingerprint', 'worker_identity', 'runtime_identity')}
                result_scope.update(
                    job_public_id=checkpoint.job_public_id, task_id=task_id_for_context, launch_nonce='9' * 64
                )
                result_context = _project(p, result_scope, '/synthetic')
                assert result_context is not None and result_context.checkpoint_fingerprint == checkpoint.fingerprint
                assert result_context.started_at is None
                # A post-replacement worker must consume the new checkpoint;
                # the old source-only authority is no longer current.
                monkeypatch.setattr(state_service, '_authority', lambda *_: None)
                job = state_service._lock_job(checkpoint.job_public_id)
                attempt = state_service._attempt_from_ledger(job, scope, observed.authority, started=False)
                stored = type('Stored', (), {'binding': attempt.binding(job.public_id)})()
                worker, selector, receipt, _ = _make_start_key(monkeypatch, stored)
                task_id = task_id_for_context
                proof = worker.sign(
                    canonical_statement(
                        {
                            'schema': 'kaori.automation.remote_facts_start.v1',
                            'binding': selector,
                            'task_id': task_id,
                            'result_key_receipt_fingerprint': receipt,
                        }
                    )
                )
                assert state_service._stage_remote_facts_started(
                    job_public_id=job.public_id,
                    task_id=task_id,
                    source_path='/synthetic',
                    proof=proof,
                    require_paired=True,
                    **scope,
                )
                assert (
                    state_service._stage_remote_facts_started(
                        job_public_id=job.public_id,
                        task_id=task_id,
                        source_path='/synthetic',
                        proof=proof,
                        require_paired=True,
                        **scope,
                    )
                    is None
                )
                running_context = _project(p, result_scope, '/synthetic')
                assert running_context is not None and running_context.started_at is not None
                assert running_context.start_fingerprint is not None
                assert _project(p, {**result_scope, 'task_id': str(uuid4())}, '/synthetic') is None
                if failure in ('material_use', 'late_material'):
                    from app.bootstrap import remote_ssh_material_operator as material
                    from tests.integrations.test_ssh_material_broker_5204 import material_plan

                    _, _, _, candidate, _, _ = material_plan.__wrapped__(monkeypatch)
                    candidate = replace(
                        candidate,
                        context_sha256=sha256(
                            __import__('app.bootstrap.result_key_operator', fromlist=['context_wire']).context_wire(
                                running_context
                            )
                        ).hexdigest(),
                        expires_at=running_context.expires_at,
                    )
                    count = 0

                    def resolve(*_, **kw):
                        nonlocal count
                        count += 1
                        if failure == 'late_material' and count > 1:
                            return None
                        return (
                            candidate if kw.get('_validate_plan') is None or kw['_validate_plan'](candidate) else None
                        )

                    monkeypatch.setattr(material, '_resolve_plan', resolve)
                    use = material.stage_material_use(p, running_context, source_path='/synthetic')
                    markers = (
                        db.session.execute(
                            select(AuditEvent).where(
                                AuditEvent.target_type == material._USE_TARGET, AuditEvent.target_id == job.public_id
                            )
                        )
                        .scalars()
                        .all()
                    )
                    if failure == 'late_material':
                        assert use is None and markers == []
                    else:
                        assert use is not None and len(markers) == 1
                        assert 'ssh-enrollment/' not in str(markers[0].metadata_json)
                        assert material.stage_material_use(p, running_context, source_path='/synthetic') is None
                        assert material.current_material_use(p, running_context, source_path='/synthetic') == (
                            candidate,
                            use,
                        )
                    assert job.status == 'running' and job.result_summary_json is None
                    return
                if failure == 'local_failure':
                    from app.bootstrap import result_failure_operator as failure_owner
                    from app.bootstrap.result_failure_operator import ResultClosure, closure_ref, stage_result_failure
                    from scripts.devcontainer.worker_authority_principals import RoleProof, role_statement

                    monkeypatch.setattr(failure_owner, 'read_protected_appointment', lambda **_: p)
                    terminated = datetime.now(UTC)
                    closure = ResultClosure('e' * 64, result_scope['launch_nonce'], 'timeout', terminated, True)
                    ref = closure_ref(running_context, closure)
                    proofs = []
                    for role, operation, nonce in (
                        ('observer', 'observe-result-cessation', 'a' * 64),
                        ('reviewer', 'confirm-result-failure', 'b' * 64),
                    ):
                        statement = role_statement(
                            p,
                            role=role,
                            operation=operation,
                            content_ref=ref,
                            nonce=nonce,
                            issued_at=terminated,
                            expires_at=terminated + timedelta(seconds=30),
                        )
                        proofs.append(RoleProof(statement, keys[role].sign(statement), nonce))
                    native = (p.review_identity_ref, p.measurement_identity_ref, p.review_root, p.runtime_root)
                    assert (
                        stage_result_failure(
                            p, running_context, replace(closure, local_removed=False), *proofs, verified_native=native
                        )
                        is None
                    )
                    assert stage_result_failure(p, running_context, closure, *proofs, verified_native=native)
                    assert stage_result_failure(p, running_context, closure, *proofs, verified_native=native) is None
                    assert job.status == 'expired' and job.result_summary_json['remote_cessation_verified'] is False
                    assert job.result_summary_json['retry_authorized'] is False
                    return
                result_now = datetime.now(UTC)
                wire = _wire(
                    worker,
                    {
                        **_payload(),
                        'binding': selector,
                        'issued_at': result_now.isoformat(),
                        'expires_at': (result_now + timedelta(seconds=10)).isoformat(),
                    },
                )
                assert state_service._stage_claimed_remote_facts_result(
                    job_public_id=job.public_id,
                    task_id=task_id,
                    source_path='/synthetic',
                    wire=wire,
                    require_paired=True,
                    **scope,
                )
                assert (
                    state_service._stage_claimed_remote_facts_result(
                        job_public_id=job.public_id,
                        task_id=task_id,
                        source_path='/synthetic',
                        wire=wire,
                        require_paired=True,
                        **scope,
                    )
                    is None
                )
                assert job.status == 'partially_succeeded'
                assert job.result_summary_json['full_preflight_verified'] is False
                assert job.result_summary_json['execution_authorized'] is False
            else:
                assert observed is None


def _exercise_transaction_owner(
    app, scope, evidence, intent, request, ack, prep, review, transition, monkeypatch, scenario
):
    """Use real paired/start/material/result/failure PostgreSQL owner commits."""
    import json

    from app.bootstrap import remote_ssh_material_operator as material
    from app.bootstrap import result_failure_operator as failure_service
    from app.bootstrap import result_transaction_operator as owner
    from app.bootstrap.result_failure_operator import ResultClosure, closure_ref
    from app.bootstrap.result_key_operator import context_wire, decode_result_context
    from app.bootstrap.runtime_decision_operator import encode_projection, project_current_decisions
    from app.infrastructure_automation import remote_paired_activation as paired
    from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimeLedger
    from scripts.devcontainer import worker_result_transaction_transport as transport
    from scripts.devcontainer.worker_authority_principals import Role, RoleProof, role_statement
    from tests.integrations.test_ssh_material_broker_5204 import material_plan
    from tests.unit.test_worker_authority_principals_6460 import fixture

    p, keys = fixture()
    p = replace(p, connection_id=scope['connection_id'])
    if scenario == 'owner_connected_parent':
        keys['runtime'] = Ed25519PrivateKey.generate()
        p = replace(p, runtime_root=keys['runtime'].public_key().public_bytes_raw())
    native = (p.review_identity_ref, p.measurement_identity_ref, p.review_root, p.runtime_root)
    ledger = RemoteRuntimeLedger(intent, request, ack, evidence.expires_at)
    decision_scope = {k: scope[k] for k in ('request_fingerprint', 'worker_identity', 'runtime_identity')}
    decision_scope['measurement_fingerprint'] = prep.measurement.fingerprint
    projection = project_current_decisions(
        p, ledger, prep, review, decision_scope, nonce='a' * 64, now=datetime.now(UTC)
    )
    assert projection is not None
    evidence = replace(evidence, target_authority_ref=projection.target_authority_ref)
    transition = replace(transition, target_authority_ref=projection.target_authority_ref)
    original_predecessors = paired._read_paired_predecessors(scope)
    assert original_predecessors is not None
    monkeypatch.setattr(
        paired,
        '_read_paired_predecessors',
        lambda _: paired._PairedPredecessors(
            ledger, prep, review, evidence, transition, original_predecessors.snapshot
        ),
    )
    for module in (service, job_service, claim_service, binding_service, state_service):
        monkeypatch.setattr(module, 'read_current_remote_runtime_admission', lambda **_: evidence)
    monkeypatch.setattr(paired, 'read_transition_admission', lambda *_, **__: transition)
    monkeypatch.setattr(
        paired,
        '_read_bound_runtime_admission',
        lambda *_, **kw: (
            None
            if kw.get('_validate') is not None and (not kw['_validate'](evidence) or not kw['current']())
            else evidence
        ),
    )
    monkeypatch.setattr(
        owner,
        '_discover_runtime_ledger_scope',
        lambda **_: {k: scope[k] for k in ('connection_id', 'maker_id', 'checker_id', 'request_fingerprint')},
    )
    monkeypatch.setattr(owner, 'read_protected_appointment', lambda **_: p)
    monkeypatch.setattr(failure_service, 'read_protected_appointment', lambda **_: p)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW', '1')
    app.config['APP_ENV'] = 'development'
    launch = owner.LaunchIdentity(str(uuid4()), 'b' * 64, 'c' * 64)

    def sign(req, role: Role = 'reviewer'):
        proof = (
            transport.sign_request(
                p, keys[role], 'owner-prove', uuid4().hex * 2, owner.request_wire(req), now=datetime.now(UTC)
            )
            if role == 'reviewer'
            else owner.authorize_request(p, keys[role], req, nonce=uuid4().hex * 2, now=datetime.now(UTC), role=role)
        )
        assert proof is not None
        return proof

    def invoke(req, observer=None):
        reviewer = sign(req)
        return transport.execute_owner_packet(
            p,
            native,
            'owner-run',
            reviewer.nonce,
            transport.owner_packet(owner.request_wire(req), reviewer, observer),
            source_path='/synthetic',
        )

    initial = owner.OwnerRequest('activate', launch, decision_scope, encode_projection(projection))
    if scenario in ('owner_prewarm', 'owner_connected_parent'):
        from app.bootstrap import result_key_operator, runtime_decision_operator, worker_authority_ledger_operator
        from app.bootstrap.runtime_decision_operator import decode_projection
        from app.bootstrap.worker_authority_ledger_operator import _wire as ledger_wire
        from app.bootstrap.worker_authority_ledger_operator import decode_bound_ledger
        from scripts.devcontainer.worker_ledger_transport import decode_read_proof
        from scripts.devcontainer.worker_result_ledger_session import (
            RoleSession,
            owner_response,
            reviewer_response,
            session_request,
        )

        monkeypatch.setattr(result_key_operator, 'read_protected_appointment', lambda **_: p)
        sign_role = RoleSession(p, launch, 'reviewer')
        db_role = RoleSession(p, launch, 'owner')
        monkeypatch.setattr(worker_authority_ledger_operator, 'read_protected_appointment', lambda **_: p)
        monkeypatch.setattr(worker_authority_ledger_operator, 'discover_current_runtime_ledger', lambda **_: ledger)
        monkeypatch.setattr(runtime_decision_operator, 'read_protected_appointment', lambda **_: p)
        monkeypatch.setattr(
            runtime_decision_operator,
            '_discover_runtime_ledger_scope',
            lambda **_: {
                'connection_id': scope['connection_id'],
                'maker_id': scope['maker_id'],
                'checker_id': scope['checker_id'],
                'request_fingerprint': scope['request_fingerprint'],
            },
        )
        monkeypatch.setattr(runtime_decision_operator, '_read_preparation_pass', lambda *a, **_: (None, ledger, prep))
        monkeypatch.setattr(runtime_decision_operator, '_review_prepared_replacement_pass', lambda *a, **_: review)
        previous_nonce = uuid4().hex * 2
        previous_wire = ledger_wire(ledger, p, previous_nonce)
        for role_session in (sign_role, db_role):
            role_session.bind_predecessor(previous_wire, previous_nonce)

        def preactivate():
            nonlocal initial

            # Real PostgreSQL reader transaction and rollback via the two
            # prewarmed role-session functions. Synthetic predecessor/authority
            # remain the same as this disposable transaction owner's fixture.
            def fresh(prove, read, packet):
                nonce = uuid4().hex * 2
                op, challenge, raw = sign_role.accept(session_request(prove, nonce, canonical_statement(packet)))
                proof = reviewer_response(sign_role, keys['reviewer'], op, challenge, raw, now=datetime.now(UTC))
                assert decode_read_proof(proof, expected_nonce=nonce) is not None
                op, challenge, body = db_role.accept(
                    session_request(read, nonce, canonical_statement({**packet, 'proof': proof.hex()}))
                )
                output = json.loads(owner_response(db_role, native, op, challenge, body))
                assert output['state'] == 'current' and output['nonce'] == nonce and not db.session().in_transaction()
                return bytes.fromhex(output['wire']), nonce

            raw, nonce = fresh(
                'ledger-prove', 'ledger-read', {'request_fingerprint': decision_scope['request_fingerprint']}
            )
            assert decode_bound_ledger(raw, appointment=p, nonce=nonce, now=datetime.now(UTC)) == ledger
            raw, nonce = fresh('decision-prove', 'decision-read', {'scope': decision_scope})
            projected = decode_projection(raw, p, decision_scope, nonce=nonce, now=datetime.now(UTC))
            assert projected is not None and projected.target_authority_ref == projection.target_authority_ref
            initial = owner.OwnerRequest('activate', launch, decision_scope, encode_projection(projected))
            for role_session in (sign_role, db_role):
                role_session.bind(owner.request_wire(initial))

        def positive(req, observer=None):
            nonce = uuid4().hex * 2
            raw = owner.request_wire(req)
            op, challenge, raw = sign_role.accept(session_request('owner-prove', nonce, raw))
            reply = reviewer_response(sign_role, keys['reviewer'], op, challenge, raw, now=datetime.now(UTC))
            reviewer = decode_read_proof(reply, expected_nonce=nonce)
            assert reviewer is not None
            packet = transport.owner_packet(raw, reviewer, observer)
            op, challenge, packet = db_role.accept(session_request('owner-run', nonce, packet))
            result = owner_response(db_role, native, op, challenge, packet, source_path='/synthetic')
            out = transport.decode_owner_outcome(result, expected_nonce=nonce)
            assert out is not None
            return out

        def fresh_context(ctx):
            nonce = uuid4().hex * 2
            raw = canonical_statement({'scope': ctx.scope})
            op, challenge, raw = sign_role.accept(session_request('result-prove', nonce, raw))
            reply = reviewer_response(sign_role, keys['reviewer'], op, challenge, raw, now=datetime.now(UTC))
            packet = canonical_statement({'scope': ctx.scope, 'proof': reply.hex()})
            op, challenge, packet = db_role.accept(session_request('result-read', nonce, packet))
            data = json.loads(owner_response(db_role, native, op, challenge, packet, source_path='/synthetic'))
            assert data['state'] == 'current' and data['nonce'] == nonce and data['wire'] == context_wire(ctx).hex()
    else:
        positive = invoke

        def fresh_context(ctx):
            pass

    with app.app_context():
        if scenario in ('owner_prewarm', 'owner_connected_parent'):
            preactivate()
        assert invoke(initial).status == 'refused'
        assert not db.session().in_transaction()
        if scenario == 'owner_unverified':
            original = owner._readback
            calls = 0

            def delayed(*args, **kwargs):
                nonlocal calls
                calls += 1
                return original(*args, **kwargs) if calls == 1 else None

            monkeypatch.setattr(owner, '_readback', delayed)
        out = positive(initial, sign(initial, 'observer'))
        if scenario == 'owner_unverified':
            assert out.status == 'committed-unverified' and out.private_wire is None
            assert invoke(initial, sign(initial, 'observer')).status == 'refused'
            with db.session.begin():
                (job,) = _jobs(scope)
                assert job.status == 'queued' and job.celery_task_id is None
                assert (
                    len(
                        db.session.execute(
                            select(AuditEvent).where(
                                AuditEvent.target_type == owner._LAUNCH_TARGET,
                                AuditEvent.target_id == job.public_id,
                            )
                        )
                        .scalars()
                        .all()
                    )
                    == 1
                )
            return
        assert out.status == 'committed' and out.private_wire is not None
        scoped = json.loads(out.private_wire)['scope']
        ctx = decode_result_context(out.private_wire, p, scoped, now=datetime.now(UTC))
        assert ctx is not None and ctx.started_at is None and ctx.checkpoint_fingerprint == out.fingerprint
        fresh_context(ctx)
        if scenario == 'owner_connected_parent':
            from tests.integrations.result_parent_postgres_fixture_5562 import exercise_parent

            def reviewer_call(operation, nonce, raw):
                op, challenge, body = sign_role.accept(session_request(operation, nonce, raw))
                return reviewer_response(sign_role, keys['reviewer'], op, challenge, body, now=datetime.now(UTC))

            result = exercise_parent(p, keys, ctx, launch, positive, fresh_context, reviewer_call, monkeypatch)
            assert result.status == 'committed' and result.fingerprint
            with db.session.begin():
                (job,) = _jobs(scope)
                assert (
                    job.status == 'partially_succeeded'
                    and job.result_summary_json['full_preflight_verified'] is False
                    and job.result_summary_json['execution_authorized'] is False
                )
                assert not db.session.get(IntegrationInstance, scope['connection_id']).enabled
            return
        assert invoke(initial, sign(initial, 'observer')).status == 'refused'
        stored = type('Stored', (), {'binding': ctx.binding})()
        worker, selector, receipt, _ = _make_start_key(monkeypatch, stored)
        start = worker.sign(
            canonical_statement(
                {
                    'schema': 'kaori.automation.remote_facts_start.v1',
                    'binding': selector,
                    'task_id': launch.task_id,
                    'result_key_receipt_fingerprint': receipt,
                }
            )
        )
        starter = owner.OwnerRequest('start', launch, ctx.scope, context_wire(ctx), start)
        assert invoke(replace(starter, launch=replace(launch, container_id='d' * 64))).status == 'refused'
        started = positive(starter)
        assert started.status == 'committed' and started.private_wire is not None
        running = decode_result_context(started.private_wire, p, ctx.scope, now=datetime.now(UTC))
        assert running is not None and running.started_at is not None
        fresh_context(running)
        assert invoke(starter).status == 'refused'
        if scenario == 'owner_failure':
            now = datetime.now(UTC)
            closure = ResultClosure(launch.container_id, launch.launch_nonce, 'timeout', now, True)
            ref = closure_ref(running, closure)
            proofs = []
            failure_roles: tuple[tuple[Role, str], ...] = (
                ('observer', 'observe-result-cessation'),
                ('reviewer', 'confirm-result-failure'),
            )
            for role, operation in failure_roles:
                nonce = uuid4().hex * 2
                statement = role_statement(
                    p,
                    role=role,
                    operation=operation,
                    content_ref=ref,
                    nonce=nonce,
                    issued_at=now,
                    expires_at=now + timedelta(seconds=30),
                )
                proofs.append(RoleProof(statement, keys[role].sign(statement), nonce))
            raw = owner.failure_wire(running, launch, closure)
            reviewer = transport.sign_request(
                p,
                keys['reviewer'],
                'owner-failure-prove',
                uuid4().hex * 2,
                transport.failure_review_packet(raw, proofs[0]),
                now=datetime.now(UTC),
            )
            assert reviewer is not None
            bad = owner.failure_wire(running, replace(launch, container_id='d' * 64), closure)
            assert (
                transport.execute_owner_packet(
                    p, native, 'owner-failure-run', reviewer.nonce, transport.owner_packet(bad, reviewer, proofs[0])
                ).status
                == 'refused'
            )
            packet = transport.owner_packet(raw, reviewer, proofs[0])
            failed = transport.execute_owner_packet(p, native, 'owner-failure-run', reviewer.nonce, packet)
            assert failed.status == 'committed' and failed.fingerprint
            assert (
                transport.decode_owner_outcome(
                    transport.outcome_wire(failed, reviewer.nonce), expected_nonce=reviewer.nonce
                )
                == failed
            )
            assert failed.private_wire == b''
            assert (
                transport.execute_owner_packet(p, native, 'owner-failure-run', reviewer.nonce, packet).status
                == 'refused'
            )
            with db.session.begin():
                (job,) = _jobs(scope)
                assert (
                    job.status == 'expired'
                    and job.result_summary_json is not None
                    and job.result_summary_json['retry_authorized'] is False
                )
            return
        now = datetime.now(UTC)
        wire = _wire(
            worker,
            {
                **_payload(),
                'binding': selector,
                'issued_at': now.isoformat(),
                'expires_at': (now + timedelta(seconds=10)).isoformat(),
            },
        )
        result = owner.OwnerRequest('result', launch, running.scope, context_wire(running), wire)
        assert invoke(result).status == 'refused'
        _, _, _, candidate, _, _ = getattr(material_plan, '__wrapped__')(monkeypatch)
        candidate = replace(
            candidate, context_sha256=sha256(context_wire(running)).hexdigest(), expires_at=running.expires_at
        )

        def resolve_fixture_plan(p, context, source_path, **kw):
            if kw.get('_validate_plan') is not None and not kw['_validate_plan'](candidate):
                return None
            if (
                kw.get('_capture_owner') is not None
                and material._project(p, context.scope, source_path, _capture_owner=kw['_capture_owner']) != context
            ):
                return None
            return candidate

        monkeypatch.setattr(material, '_resolve_plan', resolve_fixture_plan)
        use = owner.OwnerRequest('material', launch, running.scope, context_wire(running))
        assert invoke(replace(use, operation='read-material')).status == 'refused'
        marked = positive(use)
        assert marked.status == 'committed' and marked.private_wire is not None
        read = positive(replace(use, operation='read-material'))
        assert read.status == 'current' and read.private_wire == marked.private_wire
        assert invoke(use).status == 'refused'
        # Sign a fresh result after the use marker, still within the exact receipt.
        now = datetime.now(UTC)
        wire = _wire(
            worker,
            {
                **_payload(),
                'binding': selector,
                'issued_at': now.isoformat(),
                'expires_at': (now + timedelta(seconds=5)).isoformat(),
            },
        )
        committed = positive(replace(result, payload=wire))
        assert committed.status == 'committed' and committed.fingerprint
        assert invoke(replace(result, payload=wire)).status == 'refused'
        with db.session.begin():
            (job,) = _jobs(scope)
            assert job.status == 'partially_succeeded' and job.result_summary_json is not None
            assert job.result_summary_json['full_preflight_verified'] is False
            assert job.result_summary_json['execution_authorized'] is False
            connection = db.session.get(IntegrationInstance, scope['connection_id'])
            assert connection is not None and not connection.enabled


@pytest.mark.parametrize('drift', ['none', 'inventory', 'registry', 'membership', 'source', 'enabled'])
def test_replaced_target_keeps_exact_inventory_and_membership(atomic_preparation_context, monkeypatch, drift):
    from types import SimpleNamespace

    from app.infrastructure_automation import remote_paired_activation as paired
    from app.infrastructure_automation.remote_credential_admission import _TransitionMeasurementSnapshot
    from app.infrastructure_automation.remote_credential_readback import _ReplacementReadback
    from app.infrastructure_automation.remote_credential_transition import (
        RemoteCredentialTransitionReview,
        _ReplacementMember,
    )

    app, scope, evidence = atomic_preparation_context
    prep = state_service.resolve_current_runtime_preparation(**scope)
    expiry = evidence.expires_at
    now = datetime.now(UTC)
    review = RemoteCredentialTransitionReview(
        'a' * 64,
        prep.fingerprint,
        tuple(
            _ReplacementMember(
                target.asset_id,
                int(target.alias.removeprefix('kaori-')),
                f'local-{i}',
                2,
                f'remote-{i}',
                1,
                'a' * 64,
                expiry,
            )
            for i, target in enumerate(prep.targets)
        ),
        expiry,
    )
    request = {
        'profile_sha': '1' * 40,
        'execution_environment_digest': 'sha256:' + '2' * 64,
        'inventory_fingerprint': '3' * 64,
        'host_registry_fingerprint': '4' * 64,
    }
    snapshot = _TransitionMeasurementSnapshot(
        canonical_statement(request),
        b'{}',
        b'{}',
        prep.measurement,
        scope['connection_id'],
        scope['maker_id'],
        scope['checker_id'],
        now,
        expiry,
    )
    replacement = _ReplacementReadback('5' * 64, expiry)
    monkeypatch.setattr(paired, 'is_source_only_inventory_preparation', lambda connection: not connection.enabled)
    monkeypatch.setattr(paired, 'committed_source_state', lambda _: 'checked')
    assignments = [
        SimpleNamespace(id=int(t.alias.removeprefix('kaori-')), host_id=t.asset_id, role=t.role) for t in prep.targets
    ]
    if drift == 'membership':
        assignments[0].host_id = str(uuid4())
    monkeypatch.setattr(paired, '_lock_remote_target_assignments', lambda _: assignments)
    monkeypatch.setattr(
        paired,
        'preview_inventory_intent',
        lambda *_: SimpleNamespace(
            host_count=3,
            inventory_fingerprint='9' * 64 if drift == 'registry' else request['host_registry_fingerprint'],
        ),
    )
    monkeypatch.setattr(
        paired,
        'committed_inventory_receipt_review',
        lambda _: SimpleNamespace(
            state='historical_aligned',
            parser_verified=True,
            fingerprint='9' * 64 if drift == 'inventory' else request['inventory_fingerprint'],
        ),
    )
    with app.app_context(), db.session.begin():
        connection = db.session.get(IntegrationInstance, scope['connection_id'])
        connection.lifecycle_status = 'active'
        connection.enabled = drift == 'enabled'
        connection.metadata_json = {
            'source_sha': '7' * 40 if drift == 'source' else request['profile_sha'],
            'execution_environment_digest': request['execution_environment_digest'],
        }
        db.session.flush()
        observed = paired._review_replaced_target(
            scope=scope, preparation=prep, review=review, snapshot=snapshot, replacement=replacement
        )
        if drift == 'none':
            assert observed is not None and len(observed) == 64 and observed != prep.fingerprint
        else:
            assert observed is None


def test_bound_facts_preparation_cannot_cross_selector_or_savepoint(atomic_preparation_context):
    from app.infrastructure_automation.remote_facts_preparation_context import _BoundFactsPreparation

    app, scope, _ = atomic_preparation_context
    with app.app_context(), db.session.begin():
        initial = state_service._authority(scope, '/synthetic')
        assert initial is not None
        with db.session.begin_nested():
            bound = _BoundFactsPreparation._from_locked(
                scope, '/synthetic', initial.evidence, initial.preparation, initial.source
            )
            assert bound.read_admission(**scope) == initial.evidence
            assert bound.read_preparation(**scope) == initial.preparation
            assert bound.read_source('/synthetic', **scope) == initial.source
            assert bound.read_admission(**{**scope, 'worker_identity': 'automation@different'}) is None
            assert bound.read_preparation(**{**scope, 'connection_id': scope['connection_id'] + 100}) is None
            assert bound.read_source('/different', **scope) is None
            with db.session.begin_nested():
                assert bound.read_admission(**scope) == initial.evidence
        assert bound.read_admission(**scope) is None
    with app.app_context(), db.session.begin():
        assert bound.read_admission(**scope) is None


def test_bound_owner_attempt_is_exact_single_use_and_transaction_local(atomic_preparation_context):
    app, scope, _ = atomic_preparation_context
    job_id = str(uuid4())
    with app.app_context(), db.session.begin():
        initial = state_service._authority(scope, '/synthetic')
        assert initial is not None
        bound = state_service._BoundOwnerAttempt._from_locked(scope, '/synthetic', job_id, initial)
        assert (
            bound.take({**scope, 'worker_identity': 'automation@different'}, '/synthetic', job_id, require_paired=True)
            is None
        )
        assert bound.take(scope, '/different', job_id, require_paired=True) is None
        assert bound.take(scope, '/synthetic', str(uuid4()), require_paired=True) is None
        assert bound.take(scope, '/synthetic', job_id, require_paired=False) is None
        with db.session.begin_nested():
            assert bound.take(scope, '/synthetic', job_id, require_paired=True) is None
        assert bound.take(scope, '/synthetic', job_id, require_paired=True) == initial
        assert bound.take(scope, '/synthetic', job_id, require_paired=True) is None
        late = state_service._BoundOwnerAttempt._from_locked(scope, '/synthetic', job_id, initial)
    with app.app_context(), db.session.begin():
        assert late.take(scope, '/synthetic', job_id, require_paired=True) is None
