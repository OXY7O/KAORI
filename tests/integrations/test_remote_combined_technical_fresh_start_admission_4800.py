"""Source-only fresh proof nonce reservation and atomic start audit in disposable PostgreSQL."""

from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import select
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native
from test_remote_combined_technical_fresh_start_4800 import context_with_receipt
from test_remote_combined_technical_key_owner_4800 import opened as opened
from test_remote_combined_technical_owner_transport_4800 import candidate as candidate

from app.infrastructure_automation import remote_combined_technical_controller as ctl
from app.infrastructure_automation import remote_combined_technical_start_admission as ledger
from app.infrastructure_automation import remote_combined_technical_start_proof as fresh
from app.models.audit import AuditEvent
from app.models.job import JobExecution
from scripts.devcontainer import worker_combined_technical_key_delivery as key_service


@pytest.mark.parametrize(
    'fault', [None, 'wrong-nonce', 'expired', 'clock-drift', 'authority-lost', 'reservation-drift']
)
def test_exact_nonce_reserved_then_consumed_once_under_owner_lock(opened, fault):
    candidate, original, worker, _, _ = opened
    session, _, _, _, request, authority, _, keys = candidate
    context, _, _ = context_with_receipt(opened)
    reserve_at = context.offer_issued_at + timedelta(seconds=6)
    issued = reserve_at + timedelta(seconds=1)
    now = reserve_at
    current_authority = authority
    calls = 0
    stage_phase = False

    def current():
        nonlocal calls, now
        calls += 1
        if fault == 'clock-drift' and stage_phase and calls >= 4:
            now = issued + timedelta(seconds=5)
        return current_authority

    args = dict(binding=context.binding, targets=request.target.targets, read_current=current)
    with session.begin():
        reservation = ledger.stage_fresh_start_reservation(**args, context=context, nonce='9' * 64, clock=lambda: now)
        assert reservation is not None
    with session.begin():
        assert ledger.stage_fresh_start_reservation(**args, context=context, nonce='8' * 64, clock=lambda: now) is None
    challenge = fresh.issue_fresh_start_challenge(
        context, nonce='8' * 64 if fault == 'wrong-nonce' else reservation.nonce, reviewer=keys['reviewer'], now=issued
    )
    assert challenge is not None
    proof = worker.respond_fresh_start(
        context, challenge, expected_authority=authority, expected_attempt=context.attempt, now=issued
    )
    assert proof is not None
    start = ledger.CombinedFreshWorkerStart(context, proof)
    now = issued + timedelta(seconds=1)
    calls = 0
    stage_phase = True
    if fault == 'expired':
        now = challenge.expires_at
    elif fault == 'authority-lost':
        current_authority = None
    elif fault == 'reservation-drift':
        reservation = replace(reservation, fingerprint='8' * 64)
    with session.begin():
        started = ledger.stage_fresh_worker_start(
            **args, start=start, expected_reservation=reservation, clock=lambda: now
        )
        assert (started is not None) is (fault is None)
    with session.begin():
        job = session.execute(
            select(JobExecution).where(JobExecution.public_id == context.binding.job_public_id)
        ).scalar_one()
        rows = (
            session.execute(
                select(AuditEvent).where(
                    AuditEvent.target_id == context.binding.job_public_id, AuditEvent.target_type == ctl._START_TARGET
                )
            )
            .scalars()
            .all()
        )
        assert job.status == ('running' if fault is None else 'queued')
        assert len(rows) == (1 if fault is None else 0)
    if fault is None:
        # Proof freshness is checked at start, not extended for durable readback.
        now = challenge.expires_at + timedelta(seconds=1)
        with session.begin():
            assert (
                ledger.current_fresh_worker(**args, start=start, expected_reservation=reservation, now=now) == started
            )
        with session.begin():
            assert (
                ledger.stage_fresh_worker_start(
                    **args, start=start, expected_reservation=reservation, clock=lambda: now
                )
                is None
            )
        with session.begin():
            assert ctl.current_combined_attempt(**args, now=now) is None


def test_reservation_blocks_valid_legacy_start_and_no_new_nonce(opened):
    candidate, original, _, _, _ = opened
    session, p, pins, roots, request, authority, _, keys = candidate
    context, _, _ = context_with_receipt(opened)
    now = context.observation.observed_at + timedelta(milliseconds=100)
    args = dict(binding=context.binding, targets=request.target.targets, read_current=lambda: authority)
    legacy = key_service.authorize_combined_worker_start(
        p, pins, roots, original, context.receipt_wire, keys['reviewer'], now=now, read_current=lambda: context.attempt
    )
    assert legacy is not None
    with session.begin():
        reservation = ledger.stage_fresh_start_reservation(**args, context=context, nonce='9' * 64, clock=lambda: now)
        assert reservation is not None
    with session.begin():
        assert ctl.stage_combined_worker_start(**args, start=legacy, now=now) is None
    with session.begin():
        assert ledger.stage_fresh_start_reservation(**args, context=context, nonce='8' * 64, clock=lambda: now) is None


@pytest.mark.parametrize('fault', [None, 'before-commit-expiry', 'commit-unknown', 'postcommit-expiry'])
def test_outer_owner_transaction_checks_deadline_and_never_retries(opened, monkeypatch, fault):
    from app.bootstrap import combined_technical_fresh_start_owner as owner

    candidate, _, worker, _, _ = opened
    session, _, _, _, request, authority, _, keys = candidate
    context, _, _ = context_with_receipt(opened)
    now = context.offer_issued_at + timedelta(seconds=6)
    args = dict(binding=context.binding, targets=request.target.targets, read_current=lambda: authority)
    reserve = owner.run_fresh_reservation_owner(
        **args,
        context=context,
        nonce='9' * 64,
        clock=lambda: now,
        begin=session.begin,
        authorize=lambda: True,
        source_current=lambda: True,
    )
    assert reserve.status == 'committed' and reserve.value is not None
    now += timedelta(seconds=1)
    challenge = fresh.issue_fresh_start_challenge(
        context, nonce=reserve.value.nonce, reviewer=keys['reviewer'], now=now
    )
    assert challenge is not None
    proof = worker.respond_fresh_start(
        context, challenge, expected_authority=authority, expected_attempt=context.attempt, now=now
    )
    assert proof is not None
    start = ledger.CombinedFreshWorkerStart(context, proof)
    checks = []
    commit_calls = []
    original_commit = session.commit

    def source_current():
        nonlocal now
        checks.append(True)
        if fault == 'before-commit-expiry' and len(checks) == 2:
            now = challenge.expires_at
        return True

    def commit():
        nonlocal now
        commit_calls.append(True)
        if fault == 'commit-unknown':
            raise RuntimeError('simulated unknown commit')
        original_commit()
        if fault == 'postcommit-expiry':
            now = challenge.expires_at

    monkeypatch.setattr(session, 'commit', commit)
    result = owner.run_fresh_start_owner(
        **args,
        start=start,
        reservation=reserve.value,
        clock=lambda: now,
        begin=session.begin,
        authorize=lambda: True,
        source_current=source_current,
    )
    assert (
        result.status
        == {
            None: 'committed',
            'before-commit-expiry': 'refused',
            'commit-unknown': 'commit-unknown',
            'postcommit-expiry': 'committed-unverified',
        }[fault]
    )
    assert len(commit_calls) == (0 if fault == 'before-commit-expiry' else 1)
    assert not session.in_transaction()
    with session.begin():
        job = session.execute(
            select(JobExecution).where(JobExecution.public_id == context.binding.job_public_id)
        ).scalar_one()
        assert job.status == ('running' if fault in (None, 'postcommit-expiry') else 'queued')
    # A timed-out or unknown write is never retried or accepted by this call.
    if fault is not None:
        assert result.value is None
    else:
        assert result.value is not None
        again = owner.run_fresh_start_owner(
            **args,
            start=start,
            reservation=reserve.value,
            clock=lambda: now,
            begin=session.begin,
            authorize=lambda: True,
            source_current=lambda: True,
        )
        assert again.status == 'refused' and len(commit_calls) == 1


@pytest.mark.parametrize('fault', [None, 'wrong-reviewer', 'packet-drift', 'wrong-role-proof'])
def test_bound_fresh_owner_wire_has_no_legacy_or_ambient_authority(opened, monkeypatch, fault):
    from app.bootstrap import combined_technical_fresh_start_request as wire
    from app.bootstrap.combined_technical_start_operator import decode_start_owner_request

    candidate, _, worker, _, _ = opened
    session, p, pins, roots, request, authority, _, keys = candidate
    context, _, _ = context_with_receipt(opened)
    now = context.offer_issued_at + timedelta(seconds=6)
    monkeypatch.setattr(wire, 'read_protected_appointment', lambda **kw: p)
    monkeypatch.setattr(wire, 'begin_security_review_transaction', lambda: session.begin())
    monkeypatch.setattr(wire, 'review_combined_technical_source_candidate', lambda path: request.source)

    def read_pins():
        return pins, roots

    native = ('1' * 64, '2' * 64, p.review_root, p.runtime_root)
    body = wire.fresh_owner_request_wire('reserve', context, request.target.targets, nonce='9' * 64)
    assert wire.decode_fresh_owner_request(body, p, read_pins=read_pins, now=now) is not None
    assert decode_start_owner_request(body, p, read_pins=read_pins, now=now) is None
    proof = wire.prove_fresh_owner(
        p,
        keys['observer'] if fault == 'wrong-reviewer' else keys['reviewer'],
        raw=body,
        nonce='6' * 64,
        now=now,
        read_pins=read_pins,
    )
    if fault == 'wrong-reviewer':
        assert proof is None
        return
    assert proof is not None
    if fault == 'packet-drift':
        body = wire.fresh_owner_request_wire('reserve', context, request.target.targets, nonce='8' * 64)
    elif fault == 'wrong-role-proof':
        proof = replace(proof, signature=b'x' * 64)
    reserved = wire.run_bound_fresh_owner(
        p, native, body, proof, nonce='6' * 64, read_pins=read_pins, clock=lambda: now
    )
    if fault is not None:
        assert reserved.status == 'refused'
        return
    assert reserved.status == 'committed' and reserved.value is not None
    now += timedelta(seconds=1)
    challenge = fresh.issue_fresh_start_challenge(
        context, nonce=reserved.value.nonce, reviewer=keys['reviewer'], now=now
    )
    assert challenge is not None
    response = worker.respond_fresh_start(
        context, challenge, expected_authority=authority, expected_attempt=context.attempt, now=now
    )
    assert response is not None
    body = wire.fresh_owner_request_wire(
        'start',
        context,
        request.target.targets,
        nonce=reserved.value.nonce,
        reservation=reserved.value,
        proof=response,
    )
    owner_proof = wire.prove_fresh_owner(p, keys['reviewer'], raw=body, nonce='7' * 64, now=now, read_pins=read_pins)
    assert owner_proof is not None
    result = wire.run_bound_fresh_owner(
        p, native, body, owner_proof, nonce='7' * 64, read_pins=read_pins, clock=lambda: now
    )
    assert result.status == 'committed' and result.value is not None
    assert (
        wire.run_bound_fresh_owner(
            p, native, body, owner_proof, nonce='7' * 64, read_pins=read_pins, clock=lambda: now
        ).status
        == 'refused'
    )


@pytest.mark.parametrize('delay', [0.0, 0.025])
def test_real_clock_bound_owner_has_headroom_after_slow_receipt(opened, monkeypatch, delay):
    import json
    import time
    from datetime import UTC, datetime

    from app.bootstrap import combined_technical_fresh_start_request as wire
    from app.common.credential_version_proof import canonical_statement

    candidate, original, worker, _, _ = opened
    session, p, pins, roots, request, authority, _, keys = candidate

    # Real time, synthetic custody and deployment-pin delay only. This is
    # not an installed/native worker or X300 timing result.
    def clock():
        return datetime.now(UTC)

    time.sleep(max(0.0, (original.started_at + timedelta(seconds=6) - clock()).total_seconds()))
    stamp = clock()
    split = key_service.CombinedReceiptPreparationContext(
        original.mounted, original.offer, original.started_at, original.observation
    )
    prepared = key_service.prepare_split_result_key(
        p, pins, roots, split, issued_at=stamp, now=stamp, read_current=lambda: split.mounted.attempt
    )
    assert prepared is not None
    receipt = canonical_statement(
        {'payload': json.loads(prepared.statement), 'signature': keys['runtime'].sign(prepared.statement).hex()}
    )
    context = fresh.CombinedFreshStartContext(
        split.mounted.binding,
        split.mounted.attempt,
        authority,
        split.mounted.reservation,
        split.offer,
        split.started_at,
        split.observation,
        receipt,
    )
    assert stamp > context.offer_issued_at + timedelta(seconds=5)
    monkeypatch.setattr(wire, 'read_protected_appointment', lambda **kw: p)
    monkeypatch.setattr(wire, 'begin_security_review_transaction', lambda: session.begin())

    def source(_path):
        time.sleep(delay)
        return request.source

    monkeypatch.setattr(wire, 'review_combined_technical_source_candidate', source)

    def read_pins():
        time.sleep(delay)
        return pins, roots

    native = ('1' * 64, '2' * 64, p.review_root, p.runtime_root)
    body = wire.fresh_owner_request_wire('reserve', context, request.target.targets, nonce='9' * 64)
    proof = wire.prove_fresh_owner(p, keys['reviewer'], raw=body, nonce='6' * 64, now=clock(), read_pins=read_pins)
    assert proof is not None
    reserve = wire.run_bound_fresh_owner(p, native, body, proof, nonce='6' * 64, read_pins=read_pins, clock=clock)
    assert reserve.status == 'committed' and reserve.value is not None
    challenge = fresh.issue_fresh_start_challenge(
        context, nonce=reserve.value.nonce, reviewer=keys['reviewer'], now=clock()
    )
    assert challenge is not None
    response = worker.respond_fresh_start(
        context, challenge, expected_authority=authority, expected_attempt=context.attempt, now=clock()
    )
    body = wire.fresh_owner_request_wire(
        'start',
        context,
        request.target.targets,
        nonce=reserve.value.nonce,
        reservation=reserve.value,
        proof=response,
    )
    proof = wire.prove_fresh_owner(p, keys['reviewer'], raw=body, nonce='7' * 64, now=clock(), read_pins=read_pins)
    assert proof is not None
    result = wire.run_bound_fresh_owner(p, native, body, proof, nonce='7' * 64, read_pins=read_pins, clock=clock)
    elapsed = (clock() - challenge.issued_at).total_seconds()
    print(
        f'ISOLATED_FRESH_OWNER_TIMING: added_pin_delay_ms={delay * 1000:.0f}; status={result.status}; elapsed={elapsed:.3f}s'
    )
    assert result.status == 'committed' and elapsed < 4.0


def test_fresh_owner_outcome_wire_binds_committed_timestamp_and_denies_tamper(opened, monkeypatch):
    import json

    from app.bootstrap import combined_technical_fresh_start_request as wire
    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer import worker_combined_technical_fresh_owner_transport as transport

    candidate, _, worker, _, _ = opened
    session, p, pins, roots, request, authority, _, keys = candidate
    context, _, _ = context_with_receipt(opened)
    now = context.offer_issued_at + timedelta(seconds=6)
    monkeypatch.setattr(wire, 'read_protected_appointment', lambda **kw: p)
    monkeypatch.setattr(wire, 'begin_security_review_transaction', lambda: session.begin())
    monkeypatch.setattr(wire, 'review_combined_technical_source_candidate', lambda path: request.source)

    def read_pins():
        return pins, roots

    native = ('1' * 64, '2' * 64, p.review_root, p.runtime_root)

    def execute(body, transport_nonce):
        reviewer = wire.prove_fresh_owner(
            p, keys['reviewer'], raw=body, nonce=transport_nonce, now=now, read_pins=read_pins
        )
        assert reviewer is not None
        packet = transport.fresh_owner_packet(body, reviewer)
        output = transport.execute_fresh_owner(
            p, native, nonce=transport_nonce, raw=packet, read_pins=read_pins, clock=lambda: now
        )
        decoded = transport.decode_fresh_owner_outcome(
            output, p, body, nonce=transport_nonce, now=now, read_pins=read_pins
        )
        assert decoded is not None and decoded.status == 'committed'
        return decoded.value, output

    reserve_body = wire.fresh_owner_request_wire('reserve', context, request.target.targets, nonce='9' * 64)
    reserved, reserve_wire = execute(reserve_body, '6' * 64)
    assert (
        transport.decode_fresh_owner_outcome(
            reserve_wire, p, reserve_body, nonce='5' * 64, now=now, read_pins=read_pins
        )
        is None
    )
    now += timedelta(seconds=1)
    challenge = fresh.issue_fresh_start_challenge(context, nonce=reserved.nonce, reviewer=keys['reviewer'], now=now)
    response = worker.respond_fresh_start(
        context, challenge, expected_authority=authority, expected_attempt=context.attempt, now=now
    )
    body = wire.fresh_owner_request_wire(
        'start', context, request.target.targets, nonce=reserved.nonce, reservation=reserved, proof=response
    )
    started, output = execute(body, '7' * 64)
    assert started.verified_at == now
    row = json.loads(output)
    row['value']['verified_at'] = (now + timedelta(milliseconds=1)).isoformat()
    assert (
        transport.decode_fresh_owner_outcome(
            canonical_statement(row), p, body, nonce='7' * 64, now=now + timedelta(seconds=1), read_pins=read_pins
        )
        is None
    )
    assert (
        transport.decode_fresh_owner_outcome(
            output, p, body, nonce='7' * 64, now=challenge.expires_at, read_pins=read_pins
        )
        is None
    )
