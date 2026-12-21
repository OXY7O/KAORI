"""Provision grant consumption uses real PostgreSQL and never starts a worker."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app import create_app
from app.common.job_execution_contract import KUBESPRAY_APPLY_OPERATION
from app.extensions.db import db
from app.infrastructure_automation.kubernetes import provision_launch_claim as service
from app.infrastructure_automation.kubernetes.provision_launch_authority import VerifiedProvisionGrant
from app.infrastructure_automation.kubernetes.provision_launch_binding import (
    ProvisionLaunchBinding,
    ProvisionLaunchGrant,
)
from app.models.audit import AuditEvent
from app.models.integration import IntegrationInstance
from app.models.job import JobExecution
from app.models.user import User
from app.platform_operations.jobs.fingerprint import payload_fingerprint


@pytest.fixture
def prepared_claim(monkeypatch):
    if os.getenv('KAORI_QA_POSTGRES_RUNTIME_ADMISSION') != '1':
        pytest.skip('Requires disposable PostgreSQL runtime admission fixture')
    app = create_app('testing')
    unique, run_id, plan_id, reservation = (str(uuid4()) for _ in range(4))
    now = datetime.now(UTC)
    task_id = f'qa-{unique}'
    with app.app_context(), db.session.begin():
        assert db.engine.dialect.name == 'postgresql'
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
        current = ProvisionLaunchBinding(
            connection.id,
            run_id,
            plan_id,
            reservation,
            maker.id,
            'a' * 64,
            'b' * 64,
            'c' * 40,
            'sha256:' + 'd' * 64,
            'e' * 64,
            '1' * 64,
        )
        permit = VerifiedProvisionGrant(
            ProvisionLaunchGrant(current, checker.id, now - timedelta(minutes=1), now, now + timedelta(minutes=5)),
            'f' * 64,
        )
        plan = JobExecution(
            public_id=plan_id,
            job_type='infrastructure_automation',
            operation='automation_kubespray_plan_review',
            queue_name='automation',
            status='succeeded',
            requested_by_user_id=maker.id,
            integration_instance_id=connection.id,
            deduplication_key=plan_id,
            parameter_fingerprint='a' * 64,
        )
        db.session.add(plan)
        db.session.flush()
        payload = {'reservation_id': reservation, 'plan_job_public_id': plan_id, 'plan_fingerprint': 'a' * 64}
        db.session.add(
            JobExecution(
                public_id=run_id,
                job_type='infrastructure_automation',
                operation=KUBESPRAY_APPLY_OPERATION,
                queue_name='automation',
                workload_class='validation',
                status='running',
                attempt_count=1,
                max_attempts=1,
                requested_by_user_id=maker.id,
                integration_instance_id=connection.id,
                integration_type='configuration_automation',
                scope_type='ansible_source_connection',
                scope_key=str(connection.id),
                celery_task_id=task_id,
                parent_job_id=plan.id,
                deduplication_key=run_id,
                active_deduplication_key=run_id,
                started_at=now,
                payload_json=payload,
                parameter_fingerprint=payload_fingerprint(payload),
            )
        )
    monkeypatch.setattr(
        service,
        'read_verified_provision_grant',
        lambda *, current, now: permit if current == permit.grant.binding else None,
    )
    return app, current, task_id, permit


def _audit(current):
    return list(
        db.session.execute(
            select(AuditEvent).where(
                AuditEvent.target_type == 'automation_kubespray_provision_launch_claim',
                AuditEvent.target_id == current.run_public_id,
            )
        ).scalars()
    )


def test_same_run_has_one_committed_claim_even_with_concurrent_delivery(prepared_claim):
    app, current, task_id, permit = prepared_claim
    barrier = Barrier(2, timeout=5)

    def claim():
        with app.app_context(), db.session.begin():
            barrier.wait()
            return service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [job.result(timeout=15) for job in (pool.submit(claim), pool.submit(claim))]
    assert sum(result is not None for result in results) == 1
    with app.app_context(), db.session.begin():
        (event,) = _audit(current)
        assert event.metadata_json['execution_authorized'] is False
        assert (
            service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
            is None
        )


def test_revocation_after_staging_does_not_leave_consumption(prepared_claim, monkeypatch):
    app, current, task_id, permit = prepared_claim
    replies = iter((permit, None))
    monkeypatch.setattr(service, 'read_verified_provision_grant', lambda **_: next(replies))
    with app.app_context(), db.session.begin():
        assert (
            service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
            is None
        )
        assert _audit(current) == []


def test_rollback_leaves_claim_available(prepared_claim):
    app, current, task_id, permit = prepared_claim
    with app.app_context():
        transaction = db.session.begin()
        assert (
            service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
            is not None
        )
        transaction.rollback()
        with db.session.begin():
            assert _audit(current) == []
            assert (
                service._stage_provision_launch_claim(
                    current=current, task_id=task_id, expected_approver=permit.grant.approved_by
                )
                is not None
            )


@pytest.mark.parametrize('drift', ['cancel', 'attempt', 'task', 'parameter', 'target'])
def test_wrong_attempt_cancelled_run_or_changed_authority_cannot_write(prepared_claim, drift):
    app, current, task_id, permit = prepared_claim
    with app.app_context(), db.session.begin():
        job = db.session.execute(
            select(JobExecution).where(JobExecution.public_id == current.run_public_id)
        ).scalar_one()
        if drift == 'cancel':
            job.cancel_requested_at = datetime.now(UTC)
        elif drift == 'attempt':
            job.attempt_count = 2
        elif drift == 'task':
            task_id = 'wrong-task'
        elif drift == 'parameter':
            job.parameter_fingerprint = '0' * 64
        else:
            current = replace(current, targets_fingerprint='0' * 64)
        db.session.flush()
        assert (
            service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
            is None
        )
        assert _audit(current) == []


@pytest.mark.parametrize('drift', ['plan_operation', 'plan_owner', 'plan_status', 'plan_scope'])
def test_claim_denies_a_changed_parent_plan(prepared_claim, drift):
    app, current, task_id, permit = prepared_claim
    with app.app_context(), db.session.begin():
        plan = db.session.execute(
            select(JobExecution).where(JobExecution.public_id == current.plan_public_id)
        ).scalar_one()
        if drift == 'plan_operation':
            plan.operation = 'other'
        elif drift == 'plan_owner':
            plan.requested_by_user_id = permit.grant.approved_by
        elif drift == 'plan_status':
            plan.status = 'failed'
        else:
            plan.integration_instance_id = None
        db.session.flush()
        assert (
            service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
            is None
        )
        assert _audit(current) == []


def test_signed_grant_from_different_checker_cannot_be_consumed(prepared_claim):
    app, current, task_id, permit = prepared_claim
    with app.app_context(), db.session.begin():
        assert (
            service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by + 1
            )
            is None
        )
        assert _audit(current) == []


def test_launch_claim_must_be_committed_before_independent_observation(prepared_claim):
    app, current, task_id, permit = prepared_claim
    observe = service._observe_committed_provision_claim
    with app.app_context():
        with db.session.begin():
            claim = service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
            assert claim is not None
            assert not observe(claim=claim, current=current, task_id=task_id, expected_grant=permit)
        assert observe(claim=claim, current=current, task_id=task_id, expected_grant=permit)
        assert not observe(
            claim=replace(claim, fingerprint='0' * 64), current=current, task_id=task_id, expected_grant=permit
        )
        with db.session.begin():
            run = db.session.execute(
                select(JobExecution).where(JobExecution.public_id == current.run_public_id)
            ).scalar_one()
            run.cancel_requested_at = datetime.now(UTC)
        assert not observe(claim=claim, current=current, task_id=task_id, expected_grant=permit)


def test_observation_denies_rolled_back_or_revoked_claim(prepared_claim, monkeypatch):
    app, current, task_id, permit = prepared_claim
    observe = service._observe_committed_provision_claim
    with app.app_context():
        transaction = db.session.begin()
        claim = service._stage_provision_launch_claim(
            current=current, task_id=task_id, expected_approver=permit.grant.approved_by
        )
        assert claim is not None
        transaction.rollback()
        assert not observe(claim=claim, current=current, task_id=task_id, expected_grant=permit)
        with db.session.begin():
            claim = service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
        assert claim is not None
        monkeypatch.setattr(service, 'read_verified_provision_grant', lambda **kwargs: None)
        assert not observe(claim=claim, current=current, task_id=task_id, expected_grant=permit)


def test_committed_claim_denies_audit_type_substitution(prepared_claim):
    app, current, task_id, permit = prepared_claim
    with app.app_context():
        with db.session.begin():
            claim = service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
        assert claim is not None
        with db.session.begin():
            (receipt,) = _audit(current)
            # ORM change detection also treats 1 and True as equal. Force
            # the persisted type drift through a Core UPDATE and read it back.
            db.session.execute(
                update(AuditEvent)
                .where(AuditEvent.id == receipt.id)
                .values(metadata_json={**(receipt.metadata_json or {}), 'attempt': True})
            )
        with db.session.begin():
            (receipt,) = _audit(current)
            assert isinstance(receipt.metadata_json, dict)
            assert type(receipt.metadata_json['attempt']) is bool
        assert not service._observe_committed_provision_claim(
            claim=claim, current=current, task_id=task_id, expected_grant=permit
        )


def test_worker_boundary_commits_and_observes_without_permitting_execution(prepared_claim, monkeypatch):
    from app.infrastructure_automation.kubernetes import provision_launch_coordinator as coordinator

    app, current, task_id, permit = prepared_claim
    commit = coordinator._commit_current_provision_launch
    monkeypatch.setattr(
        coordinator, '_current_provision_launch_binding', lambda **kwargs: (current, permit.grant.approved_by)
    )
    monkeypatch.setattr(coordinator, 'read_verified_provision_grant', service.read_verified_provision_grant)
    args = dict(
        run_public_id=current.run_public_id,
        task_id=task_id,
        worker_fingerprint=current.worker_fingerprint,
        provision_source=None,
    )
    with app.app_context():
        with db.session.begin():
            assert commit(**args) is None
        committed = commit(**args)
        assert committed is not None
        assert committed.binding == current
        assert committed.grant == permit
        assert committed.execution_authorized is False
        assert not db.session().in_transaction()
        assert commit(**args) is None


def test_worker_boundary_does_not_return_a_claim_if_readback_fails(prepared_claim, monkeypatch):
    from app.infrastructure_automation.kubernetes import provision_launch_coordinator as coordinator

    app, current, task_id, permit = prepared_claim
    commit = coordinator._commit_current_provision_launch
    monkeypatch.setattr(
        coordinator, '_current_provision_launch_binding', lambda **kwargs: (current, permit.grant.approved_by)
    )
    monkeypatch.setattr(coordinator, 'read_verified_provision_grant', service.read_verified_provision_grant)
    monkeypatch.setattr(coordinator, '_observe_committed_provision_claim', lambda **kwargs: False)
    with app.app_context():
        assert (
            commit(
                run_public_id=current.run_public_id,
                task_id=task_id,
                worker_fingerprint=current.worker_fingerprint,
                provision_source=None,
            )
            is None
        )
        with db.session.begin():
            assert len(_audit(current)) == 1


def test_committed_claim_observer_also_denies_unrelated_outer_transaction(prepared_claim):
    app, current, task_id, permit = prepared_claim
    with app.app_context():
        with db.session.begin():
            claim = service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
        assert claim is not None
        args = dict(claim=claim, current=current, task_id=task_id, expected_grant=permit)
        assert service._observe_committed_provision_claim(**args)
        with db.session.begin():
            db.session.execute(select(1))
            assert not service._observe_committed_provision_claim(**args)
        assert service._observe_committed_provision_claim(**args)


@pytest.mark.parametrize('reject', [None, 'stale_access', 'open_caller_transaction'])
def test_combined_readback_owns_fresh_access_transactions_between_claim_checks(prepared_claim, monkeypatch, reject):
    from pathlib import Path

    from app.infrastructure_automation.kubernetes import provision_admission_readback as admission
    from app.infrastructure_automation.kubernetes.provision_access_binding import ProvisionAccessBinding
    from app.infrastructure_automation.kubernetes.provision_launch_coordinator import CommittedProvisionEvidence
    from app.infrastructure_automation.kubernetes.provision_runtime_authority import ProvisionRuntimeMeasurement
    from app.infrastructure_automation.kubernetes.provision_worker_prepare import PreparedProvisionWorker

    app, current, task_id, permit = prepared_claim
    with app.app_context():
        with db.session.begin():
            claim = service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
        assert claim is not None
        expires = permit.grant.expires_at
        runtime = ProvisionRuntimeMeasurement('3' * 64, datetime.now(UTC), expires)
        monkeypatch.setattr(admission, 'read_provision_runtime_measurement', lambda **kwargs: runtime)
        access_transactions = []

        def cancel():
            return not service._observe_committed_provision_claim(
                claim=claim, current=current, task_id=task_id, expected_grant=permit
            )

        def read_access(binding, now):
            assert binding == current and now < expires
            transaction = db.session().get_transaction()
            assert transaction is not None
            access_transactions.append(transaction)
            assert db.session.execute(select(1)).scalar_one() == 1
            digest = '5' if reject == 'stale_access' and len(access_transactions) == 2 else '4'
            return ProvisionAccessBinding(digest * 64, expires)

        prepared = PreparedProvisionWorker(
            Path('/disposable-fixture'), CommittedProvisionEvidence(claim, current, permit), cancel
        )
        if reject == 'open_caller_transaction':
            with db.session.begin():
                assert admission.read_current_provision_admission(prepared, read_access=read_access) is None
                assert not access_transactions
            return
        result = admission.read_current_provision_admission(prepared, read_access=read_access)
        if reject == 'stale_access':
            assert result is None
        else:
            assert result is not None
            assert result.credentials_authorized is False and result.execution_authorized is False
        assert len(access_transactions) == 2 and access_transactions[0] is not access_transactions[1]
        assert not db.session().in_transaction()


@pytest.mark.parametrize('state', ('current', 'cancelled', 'expired', 'rolled_back', 'wrong_attempt'))
def test_preregistration_uses_only_a_current_committed_apply_claim(prepared_claim, state):
    from app.infrastructure_automation.kubernetes import provision_admission_readback as admission
    from app.infrastructure_automation.kubernetes.provision_launch_coordinator import CommittedProvisionEvidence

    app, current, task_id, permit = prepared_claim
    with app.app_context():
        with db.session.begin():
            claim = service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
            assert claim is not None
            if state == 'rolled_back':
                db.session.rollback()
        changes = {
            'cancelled': {'cancel_requested_at': datetime.now(UTC)},
            'expired': {'expires_at': datetime.now(UTC) - timedelta(seconds=1)},
            'wrong_attempt': {'attempt_count': 0},
        }
        if state in changes:
            with db.session.begin():
                db.session.execute(
                    update(JobExecution).where(JobExecution.public_id == current.run_public_id).values(**changes[state])
                )
        evidence = CommittedProvisionEvidence(claim, current, permit)
        actual = admission.read_preregistration_claim_scope(evidence, task_id=task_id)
        if state == 'current':
            assert actual == (current.plan_fingerprint, current.run_public_id, claim.fingerprint)
        else:
            assert actual is None
        assert not db.session().in_transaction()
        with db.session.begin():
            assert len(_audit(current)) == (0 if state == 'rolled_back' else 1)


@pytest.mark.parametrize('state', ('current', 'different_run', 'cancelled_after_signature'))
def test_signed_api_pin_is_bound_to_current_persisted_apply_claim(prepared_claim, monkeypatch, state):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation.kubernetes import provision_admission_readback as admission
    from app.infrastructure_automation.kubernetes import verification
    from app.infrastructure_automation.kubernetes.provision_launch_coordinator import CommittedProvisionEvidence

    app, current, task_id, permit = prepared_claim
    with app.app_context():
        with db.session.begin():
            claim = service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by
            )
        assert claim is not None
        evidence = CommittedProvisionEvidence(claim, current, permit)
        identity = {
            'runtime': '3' * 64,
            'origin': '4' * 64,
            'ca': '5' * 64,
            'namespace': str(uuid4()),
            'credential': '6' * 64,
        }
        now = datetime.now(UTC)
        private_key = Ed25519PrivateKey.generate()
        statement = canonical_statement(
            {
                'schema': 'kaori.kubespray.preregistration_identity.v1',
                'scope': {
                    **identity,
                    'plan': current.plan_fingerprint,
                    'run': str(uuid4()) if state == 'different_run' else current.run_public_id,
                    'claim': claim.fingerprint,
                },
                'issued_at': (now - timedelta(seconds=1)).isoformat(),
                'expires_at': (now + timedelta(seconds=30)).isoformat(),
            }
        )
        real_verify = verification.verify_preregistration_identity

        def verify(*args, **kwargs):
            receipt = real_verify(*args, **kwargs)
            if receipt is not None and state == 'cancelled_after_signature':
                with db.session.begin():
                    db.session.execute(
                        update(JobExecution)
                        .where(JobExecution.public_id == current.run_public_id)
                        .values(cancel_requested_at=datetime.now(UTC))
                    )
            return receipt

        monkeypatch.setattr(verification, 'verify_preregistration_identity', verify)
        receipt = admission.read_claim_bound_api_identity(
            evidence,
            task_id=task_id,
            statement=statement,
            signature=private_key.sign(statement),
            verification_key=private_key.public_key(),
            independently_resolved_identity=identity,
        )
        if state == 'current':
            assert type(receipt) is str and len(receipt) == 64
        else:
            assert receipt is None
        assert not db.session().in_transaction()
        with db.session.begin():
            assert len(_audit(current)) == 1


@pytest.mark.parametrize('persist', (False, True))
def test_preregistration_receipt_audit_is_atomic_with_canonical_rows(prepared_claim, persist):
    from sqlalchemy.orm import Session

    from app.infrastructure_automation.kubernetes import verification_evidence
    from app.kubernetes.cluster import service as cluster_service
    from app.models.cluster import Cluster

    app, current, _, permit = prepared_claim
    receipt = '9' * 64
    with app.app_context():
        transaction = db.session.begin()
        cluster = cluster_service._stage_cluster_registration(
            name=f'qa-consumption-{uuid4()}',
            environment='laboratory',
            kubeconfig='clusters: [{cluster: {server: "https://kubespray-consumption.invalid:6443"}}]',
        )
        db.session.flush()
        cluster_id = cluster.id
        kwargs = dict(
            run_public_id=current.run_public_id,
            actor_id=permit.grant.approved_by,
            receipt_fingerprint=receipt,
            cluster_id=cluster_id,
        )
        verification_evidence.stage_preregistration_consumption_audit(**kwargs)
        with pytest.raises(verification_evidence.VerificationEvidenceDenied):
            verification_evidence.stage_preregistration_consumption_audit(**kwargs)
        query = select(AuditEvent).where(
            AuditEvent.target_type == 'job_execution',
            AuditEvent.target_id == current.run_public_id,
            AuditEvent.action == 'kubespray_preregistration_receipt_consumed',
        )
        with Session(db.engine) as independent:
            assert independent.get(Cluster, cluster_id) is None
            assert independent.scalars(query).all() == []
        if persist:
            transaction.commit()
        else:
            transaction.rollback()
        with Session(db.engine) as independent:
            audits = independent.scalars(query).all()
            assert (independent.get(Cluster, cluster_id) is not None) == persist
            assert len(audits) == int(persist)
            if persist:
                assert audits[0].metadata_json['receipt_fingerprint'] == receipt
                assert audits[0].metadata_json['cluster_id'] == cluster_id
        if persist:
            with db.session.begin(), pytest.raises(verification_evidence.VerificationEvidenceDenied):
                verification_evidence.stage_preregistration_consumption_audit(**kwargs)


def test_concurrent_preregistration_commits_exactly_one_cluster_and_receipt(prepared_claim):
    from sqlalchemy.orm import Session

    from app.infrastructure_automation.kubernetes import verification_evidence
    from app.kubernetes.cluster import service as cluster_service
    from app.models.cluster import Cluster

    app, current, _, permit = prepared_claim
    barrier = Barrier(2, timeout=10)
    names = [f'qa-contention-{uuid4()}' for _ in range(2)]

    def register(name):
        with app.app_context():
            try:
                with db.session.begin():
                    mode = db.session.connection().exec_driver_sql('SHOW transaction_isolation').scalar_one()
                    assert mode == 'read committed'
                    cluster = cluster_service._stage_cluster_registration(
                        name=name,
                        environment='laboratory',
                        kubeconfig='clusters: [{cluster: {server: "https://kubespray-consumption.invalid:6443"}}]',
                    )
                    db.session.flush()
                    barrier.wait()
                    verification_evidence.stage_preregistration_consumption_audit(
                        run_public_id=current.run_public_id,
                        actor_id=permit.grant.approved_by,
                        receipt_fingerprint='9' * 64,
                        cluster_id=cluster.id,
                    )
                return True
            except verification_evidence.VerificationEvidenceDenied:
                return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(register, names))
    assert sorted(results) == [False, True]
    with app.app_context(), Session(db.engine) as independent:
        clusters = independent.scalars(select(Cluster).where(Cluster.name.in_(names))).all()
        audits = independent.scalars(
            select(AuditEvent).where(
                AuditEvent.target_type == 'job_execution',
                AuditEvent.target_id == current.run_public_id,
                AuditEvent.action == 'kubespray_preregistration_receipt_consumed',
            )
        ).all()
        assert len(clusters) == len(audits) == 1
        assert audits[0].metadata_json['cluster_id'] == clusters[0].id


def test_receipt_audit_denies_snapshot_isolation_without_durable_unique_constraint(prepared_claim):
    from app.infrastructure_automation.kubernetes import verification_evidence
    from app.kubernetes.cluster import service as cluster_service

    app, current, _, permit = prepared_claim
    with app.app_context(), db.session.begin():
        db.session.connection().exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        cluster = cluster_service._stage_cluster_registration(
            name=f'qa-repeatable-{uuid4()}',
            environment='laboratory',
            kubeconfig='clusters: [{cluster: {server: "https://kubespray-consumption.invalid:6443"}}]',
        )
        db.session.flush()
        with pytest.raises(verification_evidence.VerificationEvidenceDenied):
            verification_evidence.stage_preregistration_consumption_audit(
                run_public_id=current.run_public_id,
                actor_id=permit.grant.approved_by,
                receipt_fingerprint='9' * 64,
                cluster_id=cluster.id,
            )
        db.session.rollback()


@pytest.mark.parametrize('case', (
    'success', 'stale_observation', 'expired_receipt', 'wrong_endpoint', 'changed_authority',
    'changed_plan', 'changed_inventory', 'cancelled', 'cancelled_after_receipt', 'audit_failure',
))
def test_first_registration_caller_is_atomic_and_never_completes_run(prepared_claim, monkeypatch, case):
    from types import SimpleNamespace

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from sqlalchemy.orm import Session

    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation.kubernetes import provision_registration as registration
    from app.infrastructure_automation.kubernetes.provision_launch_coordinator import CommittedProvisionEvidence
    from app.infrastructure_automation.kubernetes.provision_source import ProvisionSourceCandidate
    from app.infrastructure_automation.kubernetes.verification import ExpectedPilotNode
    from app.infrastructure_automation.kubernetes.verification_evidence import VerificationEvidenceDenied
    from app.models.cluster import Cluster

    app, current, task_id, permit = prepared_claim
    with app.app_context():
        assert db.engine.url.host == '127.0.0.1'
        with db.session.begin():
            claim = service._stage_provision_launch_claim(
                current=current, task_id=task_id, expected_approver=permit.grant.approved_by,
            )
        assert claim is not None
        evidence = CommittedProvisionEvidence(claim, current, permit)
        nodes = tuple(
            ExpectedPilotNode(str(uuid4()), f'node-{i}', f'10.99.0.{i + 1}', role)
            for i, role in enumerate(('control_plane', 'worker', 'worker'))
        )
        # This fixture exercises the transaction, not the already separately
        # tested Plan/inventory rederivation or a real endpoint trust resolver.
        monkeypatch.setattr(
            registration, '_current_provision_launch_binding',
            lambda **_: None if case == 'changed_plan' else (current, permit.grant.approved_by),
        )
        monkeypatch.setattr(
            registration, '_read_bound_plan_inventory',
            lambda *_, **__: SimpleNamespace(nodes=nodes[::-1] if case == 'changed_inventory' else nodes),
        )
        now = datetime.now(UTC)
        identity = {
            'runtime': '3' * 64, 'origin': '4' * 64, 'ca': '5' * 64,
            'namespace': str(uuid4()), 'credential': '6' * 64,
        }
        key = Ed25519PrivateKey.generate()
        expires = now - timedelta(seconds=1) if case == 'expired_receipt' else now + timedelta(minutes=1)
        statement = canonical_statement({
            'schema': 'kaori.kubespray.preregistration_identity.v1',
            'scope': {**identity, 'plan': current.plan_fingerprint, 'run': current.run_public_id,
                      'claim': claim.fingerprint},
            'issued_at': (now - timedelta(seconds=2)).isoformat(),
            'expires_at': expires.isoformat(),
        })
        name = f'qa-registration-caller-{uuid4()}'
        origin = 'https://kubespray-caller.invalid:6443'
        authority = registration.PreregistrationAuthority(
            tuple(sorted(identity.items())), key.public_key().public_bytes_raw(), name, 'laboratory',
            origin if case != 'wrong_endpoint' else 'https://wrong.invalid:6443',
            f'clusters: [{{cluster: {{server: "{origin}"}}}}]',
        )
        observation = registration.PreregistrationObservation(
            authority, statement, key.sign(statement), nodes, '7' * 64,
            now - timedelta(minutes=3) if case == 'stale_observation' else now,
        )

        def requalify(locked_binding):
            assert locked_binding == current
            assert db.session().in_transaction()
            return replace(authority, environment='sandbox') if case == 'changed_authority' else authority

        if case == 'cancelled':
            with db.session.begin():
                db.session.execute(
                    update(JobExecution).where(JobExecution.public_id == current.run_public_id)
                    .values(cancel_requested_at=now)
                )
        if case == 'cancelled_after_receipt':
            real_read = registration.read_claim_bound_api_identity

            def cancel_after_receipt(*args, **kwargs):
                receipt = real_read(*args, **kwargs)
                assert receipt is not None
                with db.session.begin():
                    db.session.execute(
                        update(JobExecution).where(JobExecution.public_id == current.run_public_id)
                        .values(cancel_requested_at=now)
                    )
                return receipt

            monkeypatch.setattr(registration, 'read_claim_bound_api_identity', cancel_after_receipt)
        if case == 'audit_failure':
            def fail_audit(**_):
                raise VerificationEvidenceDenied('synthetic QA failure')

            monkeypatch.setattr(registration, 'stage_preregistration_consumption_audit', fail_audit)
        kwargs = dict(
            evidence=evidence, task_id=task_id,
            provision_source=ProvisionSourceCandidate('c' * 40, 'd' * 64, 'e' * 40, 'f' * 40),
            observation=observation, read_locked_authority=requalify,
        )
        cluster_id = registration._commit_verified_registration(**kwargs)
        assert (cluster_id is not None) == (case == 'success')
        assert not db.session().in_transaction()
        replay_name = f'qa-replay-{uuid4()}'
        if case == 'success':
            replay_authority = replace(authority, name=replay_name)
            replay_kwargs = {**kwargs, 'observation': replace(observation, authority=replay_authority),
                             'read_locked_authority': lambda _: replay_authority}
            assert registration._commit_verified_registration(**replay_kwargs) is None
        with Session(db.engine) as outsider:
            assert outsider.scalar(select(Cluster).where(Cluster.name == replay_name)) is None
            clusters = outsider.scalars(select(Cluster).where(Cluster.name == name)).all()
            audits = outsider.scalars(
                select(AuditEvent).where(
                    AuditEvent.target_type == 'job_execution',
                    AuditEvent.target_id == current.run_public_id,
                    AuditEvent.action == 'kubespray_preregistration_receipt_consumed',
                )
            ).all()
            assert len(clusters) == len(audits) == int(case == 'success')
            if case == 'success':
                assert clusters[0].id == cluster_id == audits[0].metadata_json['cluster_id']
                assert registration.canonical_pilot_target(
                    clusters[0].kubernetes_connection, cluster_id=cluster_id,
                ) is not None
                assert audits[0].metadata_json['provisioning_verified'] is False
            run = outsider.scalar(select(JobExecution).where(JobExecution.public_id == current.run_public_id))
            assert run.status == 'running'
            assert run.completed_at is None
            assert run.active_deduplication_key == current.run_public_id
