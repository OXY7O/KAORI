"""Candidate-only transaction staging; disposable PostgreSQL, never a live application DB."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_material_4800 import material_owner as material_owner
from test_remote_combined_technical_replacement_owner_4800 import replacement_owner as replacement_owner
from test_remote_combined_technical_result_4800 import _binding
from test_remote_combined_technical_stream_4800 import _combined, _feed
from test_remote_technical_signed_handoff_4800 import _NOW, _TARGETS

from app.infrastructure_automation import remote_combined_technical_material as material
from app.infrastructure_automation import remote_combined_technical_stage as service
from app.infrastructure_automation.remote_combined_technical_binding import COMBINED_TECHNICAL_RESULT_OPERATION
from app.infrastructure_automation.remote_combined_technical_session import (
    combined_start_statement,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from app.models.job import JobExecution
from app.models.notification import Notification
from tests.integrations.test_remote_result_attempt_5559 import _fields


def _job_fields(binding, now):
    fields = _fields(now)
    fields.update(
        public_id=binding.job_public_id,
        operation=COMBINED_TECHNICAL_RESULT_OPERATION,
        requested_by_user_id=binding.actor_id,
        integration_instance_id=binding.connection_id,
        scope_key=str(binding.connection_id),
        resource_group=f'kubespray:combined-technical-preflight:{binding.connection_id}',
        payload_json=binding.parameters(),
        parameter_fingerprint=binding.statement()['parameter_fingerprint'],
        expires_at=now + timedelta(seconds=40),
    )
    return fields


def test_candidate_job_matches_only_exact_technical_scope():
    binding = _binding()
    job = SimpleNamespace(**_job_fields(binding, _NOW))
    assert service._match_combined_technical_attempt(job, task_id=job.celery_task_id, binding=binding, now=_NOW)
    for change in (
        {'operation': 'automation_remote_preflight_facts'},
        {'operation': 'automation_kubespray_host_preflight'},
        {'requested_by_user_id': 15},
        {'attempt_count': 2},
        {'status': 'succeeded'},
        {'resource_group': 'other'},
        {'parameter_fingerprint': 'a' * 64},
        {'result_type': 'other'},
        {'cancel_requested_at': _NOW},
    ):
        altered = SimpleNamespace(**{**_job_fields(binding, _NOW), **change})
        with pytest.raises(AutomationPilotDenied):
            service._match_combined_technical_attempt(
                altered, task_id=altered.celery_task_id, binding=binding, now=_NOW
            )


@pytest.fixture
def postgres_fixture(material_owner):
    session, values, state, now, start, proof, _plan = material_owner
    binding = values['binding']
    worker = state[3]
    with session.begin():
        receipt = material.stage_combined_material_use(**values, start=start, now=now + timedelta(seconds=4))
        assert receipt is not None
        job_id = session.execute(
            select(JobExecution.id).where(JobExecution.public_id == binding.job_public_id)
        ).scalar_one()
    statement = combined_start_statement(
        binding, start.authority.task_id, start.authority, start.started_at, proof.started.attempt.consumed.expires_at
    )
    assert worker.accept_start(
        statement, start.reviewer_signature, read_current=lambda: start.authority, now=start.started_at
    )
    wire = worker.finish(
        _feed(_combined()).finish(status='successful', rc=0),
        read_current=lambda: start.authority,
        clock=lambda: datetime.now(UTC),
    )
    assert wire is not None
    active = [
        service.CombinedTechnicalStageAuthority(
            proof.review.predecessor.context,
            binding.attempt_authority_fingerprint,
            start.authority,
            start.reviewer_signature,
            state[0].source,
            state[0],
            start,
            receipt,
        )
    ]
    yield (
        session,
        {
            'job_id': job_id,
            'task_id': start.authority.task_id,
            'binding': binding,
            'targets': _TARGETS,
            'wire': wire,
            'read_current_authority': lambda: active[0],
        },
        active,
    )


def _state(session, job_id):
    job = session.get(JobExecution, job_id, populate_existing=True)
    rows = (
        session.execute(select(Notification).where(Notification.event_type == service.COMBINED_TECHNICAL_RESULT_EVENT))
        .scalars()
        .all()
    )
    events = [row for row in rows if (row.metadata_json or {}).get('job_execution_id') == job_id]
    return job, events


def test_postgres_stage_commits_redacted_partial_and_replay_is_denied(postgres_fixture):
    session, kwargs, _active = postgres_fixture
    with session.begin():
        fingerprint = service.stage_combined_technical_result(**kwargs)
    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'partially_succeeded'
        assert job.result_type == service.COMBINED_TECHNICAL_RESULT_TYPE
        assert job.result_type != 'automation_kubespray_host_preflight_v1'
        assert job.result_summary_json['result_fingerprint'] == fingerprint
        assert job.result_summary_json['full_preflight_verified'] is False
        assert job.result_summary_json['os_supported_hosts'] == 3
        assert job.result_summary_json['capacity_qualified_hosts'] == 3
        assert job.result_summary_json['execution_authorized'] is False
        assert job.active_deduplication_key is None
        assert '172.20.10' not in str(job.result_summary_json)
        assert len(events) == 1 and not events[0].deck_visible
        with pytest.raises(AutomationPilotDenied):
            service.stage_combined_technical_result(**kwargs)


@pytest.mark.parametrize('failure', ['outer_rollback', 'audit_error', 'revoked'])
def test_postgres_stage_atomic_rollback_if_authority_or_audit_changes(postgres_fixture, monkeypatch, failure):
    session, kwargs, active = postgres_fixture
    original = service.stage_operational_activity

    def audit(**values):
        result = original(**values)
        if failure == 'audit_error':
            raise RuntimeError('fixture audit error')
        if failure == 'revoked':
            active[0] = None
        return result

    monkeypatch.setattr(service, 'stage_operational_activity', audit)
    with session.begin():
        if failure == 'outer_rollback':
            service.stage_combined_technical_result(**kwargs)
            session.rollback()
        else:
            with pytest.raises(AutomationPilotDenied):
                service.stage_combined_technical_result(**kwargs)
    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'running'
        assert job.result_summary_json is None
        assert job.active_deduplication_key
        assert events == []


@pytest.mark.parametrize('first_commit', [True, False])
def test_postgres_concurrent_technical_consumption_has_one_durable_winner(postgres_fixture, first_commit):
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue
    from time import monotonic, sleep

    from flask import current_app
    from sqlalchemy import text

    from app.extensions.db import db

    session, kwargs, _active = postgres_fixture
    app = current_app._get_current_object()
    backend_pid = Queue(maxsize=1)

    def contender():
        with app.app_context():
            other = db.session()
            with other.begin():
                other.execute(text("SET LOCAL lock_timeout = '10s'"))
                backend_pid.put(other.execute(text('SELECT pg_backend_pid()')).scalar_one())
                try:
                    service.stage_combined_technical_result(**kwargs)
                except AutomationPilotDenied:
                    return 'denied'
                return 'accepted'

    with ThreadPoolExecutor(max_workers=1) as executor:
        with session.begin():
            winner = session.execute(text('SELECT pg_backend_pid()')).scalar_one()
            fingerprint = service.stage_combined_technical_result(**kwargs)
            future = executor.submit(contender)
            waiting = backend_pid.get(timeout=5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                if winner in session.execute(text('SELECT pg_blocking_pids(:pid)'), {'pid': waiting}).scalar_one():
                    break
                sleep(0.02)
            else:
                pytest.fail('Competing transaction did not wait for the exact technical job lock')
            assert not future.done()
            if not first_commit:
                session.rollback()
        assert future.result(timeout=12) == ('denied' if first_commit else 'accepted')
    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'partially_succeeded'
        assert job.result_summary_json['result_fingerprint'] == fingerprint
        assert job.active_deduplication_key is None
        assert len(events) == 1


def test_unwired_combined_operation_is_reserved_from_generic_job_lifecycle():
    from app.platform_operations.jobs.service import (
        JobDomainReconciliationRequired,
        _require_generic_lifecycle,
        require_generic_job_creation,
    )

    with pytest.raises(JobDomainReconciliationRequired):
        require_generic_job_creation(COMBINED_TECHNICAL_RESULT_OPERATION)
    with pytest.raises(JobDomainReconciliationRequired):
        _require_generic_lifecycle(SimpleNamespace(operation=COMBINED_TECHNICAL_RESULT_OPERATION))


def test_postgres_combined_commit_refuses_missing_or_tampered_start_proof(postgres_fixture):
    session, kwargs, active = postgres_fixture
    active[0] = replace(active[0], reviewer_start_signature=bytes(64))
    with session.begin():
        with pytest.raises(AutomationPilotDenied):
            service.stage_combined_technical_result(**kwargs)
    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'running' and job.result_summary_json is None
        assert not events


def test_postgres_rejects_canonical_target_drift_after_audit(postgres_fixture, monkeypatch):
    session, kwargs, _active = postgres_fixture
    original = service.current_combined_material_use
    calls = 0

    def current(**values):
        nonlocal calls
        calls += 1
        return original(**values) if calls == 1 else None

    monkeypatch.setattr(service, 'current_combined_material_use', current)
    with session.begin():
        with pytest.raises(AutomationPilotDenied):
            service.stage_combined_technical_result(**kwargs)
    with session.begin():
        job, events = _state(session, kwargs['job_id'])
        assert job.status == 'running' and job.result_summary_json is None
        assert not events


def test_combined_posture_is_redacted_single_operation_and_never_full_ready(postgres_fixture):
    from app.infrastructure_automation.remote_combined_technical_posture import review_combined_technical_posture

    session, kwargs, _active = postgres_fixture
    connection = SimpleNamespace(
        id=kwargs['binding'].connection_id, integration_type='configuration_automation', provider_key='ansible'
    )
    with session.begin():
        job = session.get(JobExecution, kwargs['job_id'])
        assert review_combined_technical_posture(connection, job, now=datetime.now(UTC)).state == 'pending'
        service.stage_combined_technical_result(**kwargs)
    with session.begin():
        job = session.get(JobExecution, kwargs['job_id'])
        view = review_combined_technical_posture(connection, job, now=datetime.now(UTC)).presentation()
        assert view['state'] == 'partial'
        assert view['host_count'] == 3
        assert view['full_preflight_verified'] is False
        assert 'DNS Resolution' in view['remaining']
        assert 'Final Result Verification' in view['remaining']
        assert 'Remote Operation Closure' in view['remaining']
        assert (
            view['next_action'] == 'These observations cannot qualify a Plan until the remaining checks are verified.'
        )
        assert kwargs['binding'].target_review_fingerprint not in str(view)
        assert kwargs['binding'].job_public_id not in str(view)
        job.result_summary_json = {**job.result_summary_json, 'execution_authorized': True}
        assert review_combined_technical_posture(connection, job, now=datetime.now(UTC)).state == 'unqualified'
        session.rollback()


def test_latest_combined_attempt_refresh_renders_actual_state_not_older_success(postgres_fixture):
    from uuid import uuid4

    from flask import current_app, render_template_string

    from app.infrastructure_automation.remote_combined_technical_posture import committed_combined_technical_posture
    from app.models.integration import IntegrationInstance

    session, kwargs, _active = postgres_fixture
    binding = kwargs['binding']

    def render():
        with session.begin():
            connection = session.get(IntegrationInstance, binding.connection_id)
            view = committed_combined_technical_posture(connection).presentation()
        with current_app.test_request_context():
            return render_template_string(
                '{% from "integrations/components/_semantic_status.html" import integration_status %}'
                '{% import "components/operational_callout.html" as operational_callout %}'
                '{% include "infrastructure_automation/_combined_technical_posture.html" %}',
                combined_technical=view,
            )

    pending = render()
    assert 'Preflight In Progress' in pending and 'do not start another attempt' in pending
    assert 'Hosts Observed' not in pending
    with session.begin():
        service.stage_combined_technical_result(**kwargs)
    partial = render()
    assert 'Partial Evidence Recorded' in partial and 'Remaining Checks' in partial
    assert (
        '3/3' in partial
        and 'These observations cannot qualify a Plan until the remaining checks are verified.' in partial
    )
    assert 'Plan Eligibility' in partial and 'data-kaori-combined-remaining-count' in partial
    assert 'Remote Operation Closure' in partial

    with session.begin():
        # Deliberately model a later failed attempt as stored historical data;
        # no generic job creation or live execution is invoked.
        later = replace(binding, job_public_id=str(uuid4()), attempt_nonce=uuid4().hex * 2)
        now = datetime.now(UTC)
        fields = _job_fields(later, now)
        fields.update(status='failed', active_deduplication_key=None, completed_at=now, error_code='fixture_refused')
        session.add(JobExecution(**fields))
    blocked = render()
    assert 'Preflight Incomplete' in blocked and 'Review the recorded job outcome' in blocked
    assert 'Partial Evidence Recorded' not in blocked and '3/3' not in blocked
    assert blocked == render()


def test_pending_cancel_and_expiry_do_not_claim_cleanup():
    from app.infrastructure_automation.remote_combined_technical_posture import review_combined_technical_posture

    binding = _binding()
    connection = SimpleNamespace(
        id=binding.connection_id, integration_type='configuration_automation', provider_key='ansible'
    )
    job = SimpleNamespace(**_job_fields(binding, _NOW))
    ordinary = review_combined_technical_posture(connection, job, now=_NOW)
    assert ordinary.label == 'Preflight In Progress'
    job.status = 'cancel_requested'
    cancelled = review_combined_technical_posture(connection, job, now=_NOW)
    assert cancelled.label == 'Cancellation Pending'
    assert 'cleanup is not yet confirmed' in cancelled.description
    assert 'do not start another attempt' in cancelled.next_action
    expired = review_combined_technical_posture(connection, job, now=job.expires_at)
    assert expired.state == 'blocked' and expired.label == 'Attempt Window Expired'
    assert 'cleanup is not proven by expiry' in expired.description
    assert 'reconcile' in expired.next_action
    assert expired.execution_authorized is False and expired.full_preflight_verified is False
    assert binding.job_public_id not in str(expired.presentation())


def test_canonical_plan_projection_holds_after_combined_partial_result(postgres_fixture):
    from app.infrastructure_automation.kubernetes.committed_preflight import committed_kubespray_preflight
    from app.models.integration import IntegrationInstance

    session, kwargs, _active = postgres_fixture
    with session.begin():
        service.stage_combined_technical_result(**kwargs)
    with session.begin():
        connection = session.get(IntegrationInstance, kwargs['binding'].connection_id)
        connection.environment = 'development'
        session.flush()
        posture = committed_kubespray_preflight(connection)
        assert posture.state == 'blocked' and posture.facts_job_public_id is None
        assert 'combined Technical Preflight' in posture.gates[1].reason
        assert posture.presentation()['governance_verified_gates'] == 0


def test_appointed_synthetic_witness_bundle_commits_partial_pass_without_dns_or_clock(postgres_fixture):
    from hashlib import sha256

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from test_remote_combined_technical_witness_4800 import make_appointment
    from test_remote_technical_signed_handoff_4800 import _envelope

    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology

    session, kwargs, active = postgres_fixture
    binding, context = kwargs['binding'], active[0].context
    with session.begin():
        job = session.get(JobExecution, kwargs['job_id'])
        started, expiry = job.started_at, job.expires_at
    keys = {purpose: Ed25519PrivateKey.generate() for purpose in ('network_path_policy', 'privileged_identity')}
    refs = {purpose: sha256(purpose.encode()).hexdigest() for purpose in keys}
    appointment = make_appointment(binding, keys, refs, issued=started, expires=expiry)
    actual = sha256(kwargs['wire']).hexdigest()
    observations = {
        'network_path_policy': [
            {
                'kind': x.kind,
                'source_asset': x.source_asset,
                'destination_asset': x.destination_asset,
                'protocol': x.protocol,
                'port': x.port,
                'state': 'allowed',
                'native_evidence_ref': 'a' * 64,
            }
            for x in assess_technical_topology(context.inventory(), context.topology()).peer_paths
        ],
        'privileged_identity': [
            {
                'asset_id': t.asset_id,
                'effective_uid': 1000,
                'state': 'eligible',
                'privilege_scope': 'prospective_kubespray_privilege_policy',
                'native_evidence_ref': 'b' * 64,
            }
            for t in kwargs['targets']
        ],
    }
    issued = datetime.now(UTC)
    proofs = {
        p: _envelope(
            {
                'schema': 'kaori.automation.combined_technical_independent_witness.v1',
                'purpose': p,
                'binding': binding.statement(),
                'result_fingerprint': actual,
                'context_fingerprint': context.fingerprint(kwargs['targets']),
                'authority_ref': refs[p],
                'issued_at': issued.isoformat(),
                'expires_at': expiry.isoformat(),
                'observations': rows,
            },
            keys[p],
        ).hex()
        for p, rows in observations.items()
    }
    bundle = canonical_statement(
        {
            'schema': 'kaori.automation.combined_technical_witness_bundle.v1',
            'binding': binding.statement(),
            'result_fingerprint': actual,
            'appointment_fingerprint': appointment.expected_fingerprint,
            'witnesses': proofs,
            'clock': None,
        }
    )
    active[0] = replace(active[0], witness_appointment=appointment, witness_bundle_wire=bundle)
    with session.begin():
        service.stage_combined_technical_result(**kwargs)
    with session.begin():
        job = session.get(JobExecution, kwargs['job_id'])
        summary = job.result_summary_json
        assert job.status == 'partially_succeeded'
        assert summary['network_policy_status'] == summary['privilege_status'] == 'observed_policy'
        assert summary['dns_status'] == summary['clock_status'] == 'unknown'
        assert 'dns_resolution' in summary['independent_requirements']
        assert 'clock_reference' in summary['independent_requirements']
        assert summary['full_preflight_verified'] is summary['execution_authorized'] is False


@pytest.mark.parametrize('change', ['unchanged', 'qualified-policy', 'unverified-result', 'later-job'])
def test_committed_partial_does_not_reopen_unchanged_review_on_expiry(postgres_fixture, monkeypatch, change):
    """Actual committed signed synthetic result; no retries without changed exact scope."""
    from app.infrastructure_automation import remote_combined_technical_request as ledger
    from app.infrastructure_automation import remote_combined_technical_review_ui as ui
    from app.infrastructure_automation.remote_technical_context import TechnicalDnsRequirement
    from app.models.audit import AuditEvent

    session, kwargs, active = postgres_fixture
    binding = kwargs['binding']
    source = active[0].source_review
    with session.begin():
        service.stage_combined_technical_result(**kwargs)
    with session.begin():
        row = ledger._latest(ledger._REQUEST_TARGET, binding.connection_id)
        historical = ledger._historical(row, binding.connection_id)
        assert historical is not None
        target = ledger._current_target(
            source,
            actor_id=binding.actor_id,
            connection_id=binding.connection_id,
            now=datetime.now(UTC),
            dns_policy_ref=None,
            dns_requirements=(),
        )
        assert target.context_fingerprint == historical.context_fingerprint
        when = historical.expires_at + timedelta(seconds=1)
        target = replace(target, expires_at=when + timedelta(seconds=150))
        if change == 'qualified-policy':
            ctx = replace(
                target.context,
                dns_policy_ref='7' * 64,
                dns_requirements=tuple(
                    TechnicalDnsRequirement(t.asset_id, 'fixture.example.invalid', '192.0.2.10') for t in target.targets
                ),
            )
            target = replace(target, context=ctx, context_fingerprint=ctx.fingerprint(target.targets))
        if change == 'unverified-result':
            job = session.get(JobExecution, kwargs['job_id'])
            job.result_summary_json = {**job.result_summary_json, 'execution_authorized': True}
        if change == 'later-job':
            from uuid import uuid4

            later = replace(binding, job_public_id=str(uuid4()), attempt_nonce=uuid4().hex * 2)
            fields = _job_fields(later, datetime.now(UTC))
            fields.update(
                status='failed',
                active_deduplication_key=None,
                completed_at=datetime.now(UTC),
                error_code='fixture_refused',
            )
            session.add(JobExecution(**fields))
    monkeypatch.setattr(ledger, 'read_combined_technical_context', lambda **kw: target)
    with session.begin():
        prior_count = (
            session.query(AuditEvent)
            .filter_by(target_type=ledger._REQUEST_TARGET, target_id=str(binding.connection_id))
            .count()
        )
        posture = ui.review_combined_request(
            source=source, connection_id=binding.connection_id, viewer_id=binding.actor_id, now=when
        )
        res = ledger.stage_combined_request(
            source=source,
            actor_id=binding.actor_id,
            connection_id=binding.connection_id,
            now=when,
            expected_target_fingerprint=target.context_fingerprint,
        )
        if change == 'qualified-policy':
            assert posture.state == 'expired' and posture.may_request
            assert res is not None and res.request_fingerprint != historical.request_fingerprint
        else:
            assert posture.state == ('recorded' if change == 'unchanged' else 'unavailable')
            assert not posture.may_request and res is None
            assert (
                session.query(AuditEvent)
                .filter_by(target_type=ledger._REQUEST_TARGET, target_id=str(binding.connection_id))
                .count()
                == prior_count
            )
        job = session.get(JobExecution, kwargs['job_id'])
        assert job.status == 'partially_succeeded' and job.attempt_count == 1
