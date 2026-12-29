"""Exact observed start DB owner and transport tests using disposable PostgreSQL."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native
from test_remote_combined_technical_key_owner_4800 import opened as opened
from test_remote_combined_technical_owner_transport_4800 import candidate as candidate

from app.bootstrap import combined_technical_start_operator as owner
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_lifecycle import lifecycle_statement
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from scripts.devcontainer import worker_combined_technical_key_delivery as key_service
from scripts.devcontainer import worker_combined_technical_start_transport as transport


def clock():
    return datetime.now(UTC)


@pytest.fixture
def ready(opened, monkeypatch):
    candidate, context, worker, current, args = opened
    session, p, pins, roots, req, authority, intent, keys = candidate
    measured = key_service.prepare_combined_result_key(
        p, pins, roots, context, issued_at=clock(), now=clock(), read_current=current
    )
    assert measured is not None
    receipt = canonical_statement(
        {'payload': json.loads(measured.statement), 'signature': keys['runtime'].sign(measured.statement).hex()}
    )
    start = key_service.authorize_combined_worker_start(
        p, pins, roots, context, receipt, keys['reviewer'], now=clock(), read_current=current
    )
    assert start is not None
    monkeypatch.setattr(owner, 'read_protected_appointment', lambda **kw: p)
    monkeypatch.setattr(owner, 'begin_security_review_transaction', lambda: session.begin())
    monkeypatch.setattr(owner, 'review_combined_technical_source_candidate', lambda path: req.source)
    return candidate, context, start, worker, args


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'bad-observer',
        'wrong-task',
        'bad-reviewer',
        'foreign-attempt',
        'commit-unknown',
        'postcommit-readback',
        'wrong-proof',
    ],
)
def test_start_owner_binds_exact_immutable_launch_and_no_replay(ready, monkeypatch, fault):
    candidate, context, start, worker, args = ready
    session, p, pins, roots, req, authority, intent, keys = candidate
    attempt = context.mounted.attempt
    if fault == 'bad-observer':
        start = replace(start, observation=replace(start.observation, signature=b'x' * 64))
    elif fault == 'wrong-task':
        start = replace(
            start,
            observation=replace(
                start.observation,
                reservation=replace(start.observation.reservation, task_id='00000000-0000-0000-0000-000000000000'),
            ),
        )
    elif fault == 'bad-reviewer':
        start = replace(start, reviewer_signature=b'x' * 64)
    elif fault == 'foreign-attempt':
        attempt = replace(attempt, consumption_fingerprint='f' * 64)
    raw = owner.start_owner_request_wire('start', intent.binding, req.target.targets, authority, attempt, start)

    def pins_current():
        return pins, roots

    nonce = '9' * 64
    proof = transport.prove_start_owner(p, keys['reviewer'], raw=raw, nonce=nonce, now=clock(), read_pins=pins_current)
    if fault in ('bad-observer', 'wrong-task', 'bad-reviewer', 'foreign-attempt'):
        assert proof is None
        return
    assert proof is not None
    if fault == 'wrong-proof':
        proof = replace(proof, signature=b'x' * 64)
    elif fault == 'commit-unknown':

        def bad_commit():
            raise RuntimeError('synthetic uncertain commit')

        monkeypatch.setattr(session, 'commit', bad_commit)
    elif fault == 'postcommit-readback':
        original = owner.current_combined_worker
        reads = []

        def current(**kw):
            reads.append(True)
            return original(**kw) if len(reads) == 1 else None

        monkeypatch.setattr(owner, 'current_combined_worker', current)
    packet = transport.start_owner_packet(raw, proof)
    output = transport.execute_start_owner(
        p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root), nonce=nonce, raw=packet, read_pins=pins_current
    )
    result = transport.decode_start_outcome(output, p, raw, nonce=nonce, now=clock(), read_pins=pins_current)
    assert result is not None and result.status == (
        'committed'
        if fault is None
        else 'commit-unknown'
        if fault == 'commit-unknown'
        else 'committed-unverified'
        if fault == 'postcommit-readback'
        else 'refused'
    )
    assert not session.in_transaction()
    with session.begin():
        job = session.execute(
            select(JobExecution).where(JobExecution.public_id == intent.binding.job_public_id)
        ).scalar_one()
        assert job.status == ('running' if fault in (None, 'postcommit-readback') else 'queued')
        event = session.execute(
            select(AuditEvent).where(
                AuditEvent.target_id == intent.binding.job_public_id,
                AuditEvent.target_type == 'automation_combined_technical_worker_start',
            )
        ).scalar_one_or_none()
        assert (event is not None) == (fault in (None, 'postcommit-readback'))
        if event:
            record = event.metadata_json
            assert record['launch_nonce'] == context.mounted.reservation.nonce
            assert (
                record['native_capture_ref'] == start.observation.native_capture_ref
                and record['container_id'] == start.observation.container_id
            )
    if fault is None:
        read_raw = owner.start_owner_request_wire(
            'read-start', intent.binding, req.target.targets, authority, attempt, start
        )
        read_nonce = '8' * 64
        proof = transport.prove_start_owner(
            p, keys['reviewer'], raw=read_raw, nonce=read_nonce, now=clock(), read_pins=pins_current
        )
        assert proof is not None
        read = transport.execute_start_owner(
            p,
            ('1' * 64, '2' * 64, p.review_root, p.runtime_root),
            nonce=read_nonce,
            raw=transport.start_owner_packet(read_raw, proof),
            read_pins=pins_current,
        )
        observed = transport.decode_start_outcome(
            read, p, read_raw, nonce=read_nonce, now=clock(), read_pins=pins_current
        )
        assert observed is not None and observed.status == 'current' and observed.value == result.value
        # A different correctly signed capture is still not the committed start.
        obs = replace(start.observation, native_capture_ref='e' * 64)
        obs = replace(
            obs,
            signature=keys['observer'].sign(
                lifecycle_statement(
                    intent.binding, attempt, obs, observer_ref=authority.evidence.observer_authority_ref
                )
            ),
        )
        changed = owner.start_owner_request_wire(
            'read-start', intent.binding, req.target.targets, authority, attempt, replace(start, observation=obs)
        )
        changed_proof = transport.prove_start_owner(
            p, keys['reviewer'], raw=changed, nonce='a' * 64, now=clock(), read_pins=pins_current
        )
        assert changed_proof is not None
        output = transport.execute_start_owner(
            p,
            ('1' * 64, '2' * 64, p.review_root, p.runtime_root),
            nonce='a' * 64,
            raw=transport.start_owner_packet(changed, changed_proof),
            read_pins=pins_current,
        )
        assert (
            transport.decode_start_outcome(
                output, p, changed, nonce='a' * 64, now=clock(), read_pins=pins_current
            ).status
            == 'refused'
        )
        replay = transport.execute_start_owner(
            p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root), nonce=nonce, raw=packet, read_pins=pins_current
        )
        assert (
            transport.decode_start_outcome(replay, p, raw, nonce=nonce, now=clock(), read_pins=pins_current).status
            == 'refused'
        )
        # Readback after the original launch-proof freshness does not extend the
        # attempt or rely on a fresh launch, but reauthenticates its exact audit.
        later = start.observation.expires_at + timedelta(seconds=1)
        if later < attempt.consumed.expires_at:
            assert owner.decode_start_owner_request(read_raw, p, read_pins=pins_current, now=later) is not None
            assert (
                owner.decode_start_owner_request(raw, p, read_pins=pins_current, now=later, require_fresh=True) is None
            )


def test_shared_owner_cleanup_fault_cannot_turn_commit_into_retryable_refusal():
    from app.bootstrap.combined_technical_owner_transaction import run_verified_owner_transaction

    class Fixture:
        new = dirty = deleted = ()

        def in_transaction(self):
            return False

        def commit(self):
            pass

        def rollback(self):
            raise RuntimeError('synthetic cleanup uncertainty')

    value = object()
    result = run_verified_owner_transaction(
        session=Fixture(),
        begin=lambda: None,
        authorize=lambda: True,
        source_current=lambda: True,
        read=lambda: value,
        stage=lambda: value,
        fingerprint=lambda v: '9' * 64,
        before_commit=lambda v: True,
    )
    assert result.status == 'committed-unverified' and result.fingerprint == '9' * 64 and result.value is None


@pytest.mark.parametrize('fault', [None, 'lost-response', 'post-response-drift', 'wrong-proof'])
def test_parent_start_dispatch_is_one_shot_and_ambiguity_is_not_refusal(ready, monkeypatch, fault):
    import secrets

    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
    from scripts.devcontainer.worker_authority_principals import _encode
    from scripts.devcontainer.worker_ledger_transport import encode_read_proof

    candidate, context, start, _, _ = ready
    session, p, pins, roots, req, authority, intent, keys = candidate
    raw = owner.start_owner_request_wire(
        'start', intent.binding, req.target.targets, authority, context.mounted.attempt, start
    )
    nonce = '9' * 64
    monkeypatch.setattr(secrets, 'token_hex', lambda size: nonce)
    checks = []
    calls = []

    def current():
        checks.append(True)
        if fault == 'post-response-drift' and len(checks) > 2:
            raise ValueError('fixture drift')

    bound = BoundLedger(
        p.project,
        p.cluster,
        p.source_revision,
        p.source_revision,
        pins.image,
        '/workspace/kaori',
        p.connection_id,
        1,
        {},
        _encode(p),
        b'',
        b'',
        current,
    )

    def read_pins():
        return pins, roots

    def exchange(op, body, timeout, actual_nonce):
        assert actual_nonce == nonce
        calls.append(op)
        if op == 'combined-start-prove':
            proof = transport.prove_start_owner(
                p, keys['reviewer'], raw=body, nonce=nonce, now=clock(), read_pins=read_pins
            )
            assert proof is not None and timeout == 20
            return encode_read_proof(replace(proof, signature=b'x' * 64) if fault == 'wrong-proof' else proof)
        assert op == 'combined-start-run' and timeout == 40
        value = transport.execute_start_owner(
            p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root), nonce=nonce, raw=body, read_pins=read_pins
        )
        return None if fault == 'lost-response' else value

    result = transport.invoke_combined_start_owner(bound, raw, read_pins=read_pins, clock=clock, exchange=exchange)
    assert result.status == (
        'committed'
        if fault is None
        else 'commit-unknown'
        if fault == 'lost-response'
        else 'committed-unverified'
        if fault == 'post-response-drift'
        else 'refused'
    )
    assert calls == (
        ['combined-start-prove'] if fault == 'wrong-proof' else ['combined-start-prove', 'combined-start-run']
    )
    with session.begin():
        job = session.execute(
            select(JobExecution).where(JobExecution.public_id == intent.binding.job_public_id)
        ).scalar_one()
        assert job.status == ('queued' if fault == 'wrong-proof' else 'running')
