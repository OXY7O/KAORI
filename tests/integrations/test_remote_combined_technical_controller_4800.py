"""Disposable PostgreSQL admission consumption; no live grants or dispatch."""

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select
from test_remote_combined_technical_admission_4800 import _fixture
from test_remote_combined_technical_result_4800 import _binding
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _TARGETS, _envelope

from app.infrastructure_automation import remote_combined_technical_controller as service
from app.infrastructure_automation import remote_combined_technical_request as request_owner
from app.infrastructure_automation.remote_combined_technical_context import (
    CombinedTechnicalContextSnapshot,
    combined_target_authority_ref,
)
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedWorkerAuthority,
    CombinedWorkerSession,
    combined_start_statement,
)
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from scripts.devcontainer.worker_authority_observation import selected_ee_release


class FixtureAuthorityState(list):
    pass


@pytest.fixture
def controller(monkeypatch, request):
    if os.getenv('KAORI_QA_POSTGRES_RESULT_ATTEMPT') != '1':
        pytest.skip('Requires disposable PostgreSQL CI fixture')
    from app import create_app
    from app.extensions.db import db
    from app.models.integration import IntegrationInstance
    from app.models.user import User

    app = create_app('testing')
    with app.app_context():
        assert db.engine.dialect.name == 'postgresql'
        session = db.session()
        now = datetime.now(UTC) - timedelta(seconds=8)
        unique = uuid4().hex
        with session.begin():
            actor = User(username='qa-maker-' + unique, email=unique + '@example.invalid')
            checker = User(username='qa-checker-' + unique, email='checker-' + unique + '@example.invalid')
            connection = IntegrationInstance(
                integration_type='configuration_automation',
                provider_key='ansible',
                adapter_key='ansible',
                name='qa-' + unique,
                enabled=False,
            )
            session.add_all([actor, checker, connection])
            session.flush()
            context = replace(_context(), connection_id=connection.id)
            context = replace(
                context,
                target_authority_ref=combined_target_authority_ref(
                    actor_id=actor.id,
                    connection_id=connection.id,
                    source_review_fingerprint=combined_technical_source_fingerprint(),
                    inventory_source_revision='a' * 40,
                    inventory_store_binding=context.inventory_store_binding,
                    host_registry_fingerprint=context.host_registry_fingerprint,
                    access_prerequisite_fingerprint=context.host_access_fingerprint,
                    targets=_TARGETS,
                    execution_environment_digest=selected_ee_release().manifest_digest,
                ),
            )
            if getattr(request, 'param', None) == 'dns':
                from test_remote_combined_dns_policy_4800 import qualify

                context = qualify(
                    context, _TARGETS, issued=now - timedelta(seconds=1), expires=now + timedelta(seconds=150), now=now
                ).context
            binding = replace(
                _binding(),
                ee_digest=selected_ee_release().manifest_digest,
                actor_id=actor.id,
                connection_id=connection.id,
                job_public_id=str(uuid4()),
                target_review_fingerprint=context.fingerprint(_TARGETS),
                attempt_nonce=unique * 2,
            )
            assert checker.id == actor.id + 1
        result_root = Ed25519PrivateKey.generate()
        reviewer_signer = Ed25519PrivateKey.generate()
        profile, policy = combined_technical_source_policy_blobs()
        source = CombinedTechnicalSourceReview(
            TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
        )
        # Explicit synthetic upstream target/roles; actual request, decision,
        # admission and worker ownership are locked PostgreSQL records.
        target = CombinedTechnicalContextSnapshot(
            context,
            _TARGETS,
            context.fingerprint(_TARGETS),
            source.revision,
            'a' * 40,
            binding.ee_digest,
            now + timedelta(seconds=150),
        )
        monkeypatch.setattr(service, 'read_combined_technical_context', lambda **kwargs: target)
        monkeypatch.setattr(request_owner, 'read_combined_technical_context', lambda **kwargs: target)
        monkeypatch.setattr(request_owner, '_eligible_maker', lambda actor_id: actor_id == binding.actor_id)
        monkeypatch.setattr(request_owner, '_eligible_checker', lambda checker_id: checker_id == binding.actor_id + 1)
        with session.begin():
            requested = request_owner.stage_combined_request(
                source=source, actor_id=binding.actor_id, connection_id=binding.connection_id, now=now
            )
            assert requested is not None
        with session.begin():
            acknowledged = request_owner.stage_combined_acknowledgement(
                source=source,
                actor_id=binding.actor_id,
                checker_id=binding.actor_id + 1,
                connection_id=binding.connection_id,
                expected_request_fingerprint=requested.request_fingerprint,
                now=now,
            )
            assert acknowledged is not None
        binding = replace(binding, job_public_id=requested.job_public_id, attempt_nonce=requested.attempt_nonce)
        binding, evidence, _measurement, _intent, observer, _maker, checker_signer = _fixture(binding, now=now)
        authority = service.CombinedControllerAuthority(
            source,
            evidence,
            result_root.public_key().public_bytes_raw(),
            'e' * 64,
            reviewer_signer.public_key().public_bytes_raw(),
            'f' * 64,
            dns_policy_ref=context.dns_policy_ref,
            dns_requirements=context.dns_requirements,
        )
        state = FixtureAuthorityState([authority, result_root, reviewer_signer])
        state.checker_signer = checker_signer
        state.observer = observer
        state.requested = requested
        state.acknowledged = acknowledged
        state.target = target
        values = dict(binding=binding, targets=_TARGETS, read_current=lambda: state[0])
        yield session, values, state, now


def test_atomic_combined_admission_creates_only_one_inert_job_and_current_marker(controller):
    session, values, state, now = controller
    with session.begin():
        attempt = service.stage_combined_attempt(**values, now=now + timedelta(seconds=1))
        assert attempt is not None
        assert attempt.execution_authorized is False
    with session.begin():
        job = session.execute(
            select(JobExecution).where(JobExecution.public_id == values['binding'].job_public_id)
        ).scalar_one()
        assert job.status == 'queued' and job.celery_task_id is None and job.started_at is None
        assert job.attempt_count == 0 and job.max_attempts == 1
        assert service.current_combined_attempt(**values, now=now + timedelta(seconds=61)) == attempt
        assert service.stage_combined_attempt(**values, now=now + timedelta(seconds=2)) is None
    state[0] = None
    with session.begin():
        assert service.current_combined_attempt(**values, now=now + timedelta(seconds=3)) is None


def test_rollback_removes_entire_job_and_one_use_marker(controller, monkeypatch):
    session, values, state, now = controller
    original = state[0]
    calls = 0

    def read():
        nonlocal calls
        calls += 1
        return original if calls == 1 else None

    with session.begin():
        assert (
            service.stage_combined_attempt(**{**values, 'read_current': read}, now=now + timedelta(seconds=1)) is None
        )
    with session.begin():
        assert (
            session.execute(
                select(JobExecution.id).where(JobExecution.public_id == values['binding'].job_public_id)
            ).first()
            is None
        )
        assert (
            session.execute(
                select(AuditEvent.id).where(AuditEvent.target_id == values['binding'].job_public_id)
            ).first()
            is None
        )


def test_authority_expiry_or_freshness_does_not_create_job(controller):
    session, values, _state, now = controller
    with session.begin():
        assert service.stage_combined_attempt(**values, now=now + timedelta(seconds=60)) is None
        assert (
            session.execute(
                select(JobExecution.id).where(JobExecution.public_id == values['binding'].job_public_id)
            ).first()
            is None
        )


def _fixture_launch(values, state, attempt, offer, started_at, reservation, *, image='sha256:' + 'a' * 64):
    from app.infrastructure_automation.remote_combined_technical_lifecycle import (
        CombinedLifecycleObservation,
        lifecycle_statement,
    )

    observation = CombinedLifecycleObservation(
        'created',
        reservation,
        'c' * 64,
        image,
        'd' * 64,
        offer.public_key,
        started_at,
        min(started_at + timedelta(seconds=60), attempt.consumed.expires_at),
        b'',
    )
    return replace(
        observation,
        signature=state.observer.sign(
            lifecycle_statement(
                values['binding'], attempt, observation, observer_ref=state[0].evidence.observer_authority_ref
            )
        ),
    )


def _start_fixture(values, state, attempt, started_at, task_id=None, reservation=None):
    binding = values['binding']
    root, checker = state[1:3]
    from app.infrastructure_automation.remote_combined_technical_lifecycle import CombinedLaunchReservation

    task_id = task_id or str(uuid4())
    reservation = reservation or CombinedLaunchReservation(task_id, '7' * 64)
    session = CombinedWorkerSession(binding, _TARGETS, task_id, started_at, attempt.consumed.expires_at)
    offer = session.offer()
    receipt = _envelope(
        {
            'schema': 'kaori.automation.combined_technical_result_key.v1',
            'purpose': 'combined_technical_observation_result',
            'state': 'active',
            'binding': binding.statement(),
            'public_key': offer.public_key.hex(),
            'issued_at': started_at.isoformat(),
            'expires_at': attempt.consumed.expires_at.isoformat(),
        },
        root,
    )
    owner = CombinedWorkerAuthority(
        binding.statement()['parameter_fingerprint'],
        task_id,
        root.public_key().public_bytes_raw(),
        receipt,
        checker.public_key().public_bytes_raw(),
        state[0].reviewer_authority_ref,
    )
    statement = combined_start_statement(binding, owner.task_id, owner, started_at, attempt.consumed.expires_at)
    observation = _fixture_launch(values, state, attempt, offer, started_at, reservation)
    return session, service.CombinedWorkerStartEvidence(offer, owner, checker.sign(statement), started_at, observation)


def test_combined_claim_binds_one_worker_and_durable_reviewer_start(controller):
    db_session, values, state, now = controller
    with db_session.begin():
        attempt = service.stage_combined_attempt(**values, now=now + timedelta(seconds=1))
        assert attempt is not None
    started_at = now + timedelta(seconds=2)
    worker, start = _start_fixture(values, state, attempt, started_at)
    with db_session.begin():
        claimed = service.stage_combined_worker_start(**values, start=start, now=started_at)
        assert claimed is not None and claimed.execution_authorized is False
    with db_session.begin():
        assert service.current_combined_worker(**values, start=start, now=now + timedelta(seconds=3)) == claimed
        job = db_session.execute(
            select(JobExecution).where(JobExecution.public_id == values['binding'].job_public_id)
        ).scalar_one()
        assert job.status == 'running' and job.attempt_count == 1
        assert job.celery_task_id == start.authority.task_id and job.started_at == started_at
        assert service.stage_combined_worker_start(**values, start=start, now=now + timedelta(seconds=3)) is None
    assert worker.accept_start(
        combined_start_statement(
            values['binding'], start.authority.task_id, start.authority, started_at, attempt.consumed.expires_at
        ),
        start.reviewer_signature,
        read_current=lambda: start.authority,
        now=started_at,
    )
    with db_session.begin():
        assert (
            service.current_combined_worker(
                **values, start=replace(start, reviewer_signature=bytes(64)), now=started_at
            )
            is None
        )


def test_wrong_result_root_or_reviewer_refuses_combined_start(controller):
    db_session, values, state, now = controller
    with db_session.begin():
        attempt = service.stage_combined_attempt(**values, now=now + timedelta(seconds=1))
        assert attempt is not None
    started_at = now + timedelta(seconds=2)
    _worker, start = _start_fixture(values, state, attempt, started_at)
    with db_session.begin():
        altered = replace(
            start, authority=replace(start.authority, root_public_key=state[2].public_key().public_bytes_raw())
        )
        assert service.stage_combined_worker_start(**values, start=altered, now=started_at) is None
        assert service.current_combined_attempt(**values, now=started_at) == attempt


def test_separate_decision_checker_cannot_sign_internal_worker_start(controller):
    db_session, values, state, now = controller
    with db_session.begin():
        attempt = service.stage_combined_attempt(**values, now=now + timedelta(seconds=1))
        assert attempt is not None
    started_at = now + timedelta(seconds=2)
    worker, start = _start_fixture(values, state, attempt, started_at)
    checker_authority = replace(
        start.authority,
        reviewer_public_key=state[0].evidence.checker_key,
        reviewer_authority_ref=state[0].evidence.checker_authority_ref,
    )
    signed = state.checker_signer.sign(
        combined_start_statement(
            values['binding'], start.authority.task_id, checker_authority, started_at, attempt.consumed.expires_at
        )
    )
    with db_session.begin():
        assert (
            service.stage_combined_worker_start(
                **values, start=replace(start, authority=checker_authority, reviewer_signature=signed), now=started_at
            )
            is None
        )
        assert service.stage_combined_worker_start(**values, start=start, now=started_at) is not None
    worker.discard()


def test_combined_request_decision_is_exact_idempotent_and_withdrawal_stops_attempt(controller):
    session, values, state, now = controller
    binding = values['binding']
    source = state[0].source
    with session.begin():
        request = request_owner.stage_combined_request(
            source=source,
            actor_id=binding.actor_id,
            connection_id=binding.connection_id,
            now=now + timedelta(seconds=1),
        )
        assert request == state.requested
        assert (
            request_owner.stage_combined_acknowledgement(
                source=source,
                actor_id=binding.actor_id,
                checker_id=binding.actor_id,
                connection_id=binding.connection_id,
                expected_request_fingerprint=request.request_fingerprint,
                now=now + timedelta(seconds=1),
            )
            is None
        )
        assert (
            request_owner.current_combined_request_decision(
                binding,
                values['targets'],
                source=source,
                target=state.target,
                checker_id=binding.actor_id + 1,
                now=now + timedelta(seconds=1),
            )
            == state.acknowledged
        )
    with session.begin():
        assert service.stage_combined_attempt(**values, now=now + timedelta(seconds=2)) is not None
    with session.begin():
        assert request_owner.stage_combined_withdrawal(
            source=source,
            actor_id=binding.actor_id,
            connection_id=binding.connection_id,
            decision_actor_id=binding.actor_id,
            expected_request_fingerprint=request.request_fingerprint,
            now=now + timedelta(seconds=3),
        )
    with session.begin():
        assert service.current_combined_attempt(**values, now=now + timedelta(seconds=4)) is None
        assert (
            request_owner.stage_combined_request(
                source=source,
                actor_id=binding.actor_id,
                connection_id=binding.connection_id,
                now=now + timedelta(seconds=4),
            )
            is None
        )
