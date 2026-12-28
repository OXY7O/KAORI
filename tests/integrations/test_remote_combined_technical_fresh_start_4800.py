"""Split receipt and fresh possession evidence: isolated canonical admission fixture."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native
from test_remote_combined_technical_key_owner_4800 import opened as opened
from test_remote_combined_technical_owner_transport_4800 import candidate as candidate

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_combined_technical_start_proof as fresh
from scripts.devcontainer import worker_combined_technical_key_delivery as key_service


def context_with_receipt(opened):
    candidate, value, worker, _, _ = opened
    _, p, pins, roots, _, authority, _, keys = candidate
    stamp = value.observation.observed_at + timedelta(milliseconds=10)
    prepared = key_service.prepare_combined_result_key(
        p, pins, roots, value, issued_at=stamp, now=stamp, read_current=lambda: value.mounted.attempt
    )
    assert prepared is not None
    receipt = canonical_statement(
        {'payload': json.loads(prepared.statement), 'signature': keys['runtime'].sign(prepared.statement).hex()}
    )
    context = fresh.CombinedFreshStartContext(
        value.mounted.binding,
        value.mounted.attempt,
        authority,
        value.mounted.reservation,
        value.offer,
        value.started_at,
        value.observation,
        receipt,
    )
    return context, worker, keys


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'wrong-nonce',
        'wrong-worker-signature',
        'wrong-reviewer-signature',
        'expired',
        'future',
        'receipt-drift',
        'reservation-drift',
        'owner-changed',
        'expiry-during-read',
    ],
)
def test_fresh_start_after_original_offer_window(opened, fault):
    context, worker, keys = context_with_receipt(opened)
    issued = context.offer_issued_at + timedelta(seconds=7)
    assert issued > context.offer_issued_at + timedelta(seconds=5)
    challenge = fresh.issue_fresh_start_challenge(context, nonce='9' * 64, reviewer=keys['reviewer'], now=issued)
    assert challenge is not None
    assert challenge.expires_at == issued + timedelta(seconds=5)
    proof = worker.respond_fresh_start(
        context,
        challenge,
        expected_authority=context.authority,
        expected_attempt=context.attempt,
        now=issued + timedelta(milliseconds=100),
    )
    assert proof is not None
    assert (
        worker.respond_fresh_start(
            context,
            challenge,
            expected_authority=context.authority,
            expected_attempt=context.attempt,
            now=issued + timedelta(milliseconds=200),
        )
        is None
    )
    assert not worker.ready_for_native(
        binding=context.binding,
        targets=opened[1].mounted.targets,
        task_id=context.reservation.task_id,
        read_current=lambda: None,
        now=issued,
    )
    nonce = '9' * 64
    now = issued + timedelta(seconds=1)
    current = context.attempt

    def read_current():
        nonlocal now
        if fault == 'expiry-during-read':
            now = challenge.expires_at
        return current

    if fault == 'wrong-nonce':
        nonce = '8' * 64
    elif fault == 'wrong-worker-signature':
        proof = replace(proof, signature=b'x' * 64)
    elif fault == 'wrong-reviewer-signature':
        proof = replace(proof, challenge=replace(challenge, reviewer_signature=b'x' * 64))
    elif fault == 'expired':
        now = challenge.expires_at
    elif fault == 'future':
        now = issued - timedelta(milliseconds=1)
    elif fault == 'receipt-drift':
        context = replace(context, receipt_wire=context.receipt_wire + b' ')
    elif fault == 'reservation-drift':
        context = replace(context, reservation=replace(context.reservation, nonce='8' * 64))
    elif fault == 'owner-changed':
        current = None
    assert fresh.verify_fresh_start_proof(
        context, proof, expected_nonce=nonce, clock=lambda: now, read_current=read_current
    ) is (fault is None)


def test_fresh_challenge_requires_exact_reviewer_and_cannot_extend_observation(opened):
    context, _, keys = context_with_receipt(opened)
    issued = context.observation.expires_at - timedelta(seconds=2)
    assert fresh.issue_fresh_start_challenge(context, nonce='9' * 64, reviewer=keys['observer'], now=issued) is None
    challenge = fresh.issue_fresh_start_challenge(context, nonce='9' * 64, reviewer=keys['reviewer'], now=issued)
    assert challenge is not None and challenge.expires_at == context.observation.expires_at
    assert (
        fresh.issue_fresh_start_challenge(
            context, nonce='9' * 64, reviewer=keys['reviewer'], now=context.observation.expires_at
        )
        is None
    )


@pytest.mark.parametrize('fault', [None, 'wrong-authorization', 'expired', 'owner-lost', 'late-observation'])
def test_split_receipt_preparation_after_initial_offer_window(opened, monkeypatch, fault):
    import base64

    from app.infrastructure_automation.remote_combined_technical_lifecycle import lifecycle_statement

    candidate, original, worker, _, _ = opened
    _, p, pins, roots, _, authority, _, keys = candidate
    now = original.started_at + timedelta(seconds=7)
    split = key_service.CombinedReceiptPreparationContext(
        original.mounted, original.offer, original.started_at, original.observation
    )
    if fault == 'late-observation':
        observation = replace(split.observation, observed_at=original.started_at + timedelta(seconds=6))
        observation = replace(
            observation,
            signature=keys['observer'].sign(
                lifecycle_statement(
                    split.mounted.binding,
                    split.mounted.attempt,
                    observation,
                    observer_ref=authority.evidence.observer_authority_ref,
                )
            ),
        )
        split = replace(split, observation=observation)

    owner_lost = False

    def current():
        return None if owner_lost else split.mounted.attempt

    assert (
        key_service.prepare_combined_result_key(p, pins, roots, split, issued_at=now, now=now, read_current=current)
        is None
    )
    prepared = key_service.prepare_split_result_key(p, pins, roots, split, issued_at=now, now=now, read_current=current)
    if fault == 'late-observation':
        assert prepared is None
        return
    assert prepared is not None
    proof = key_service.authorize_split_result_key(
        p, pins, roots, split, prepared, keys['reviewer'], nonce='9' * 64, now=now, read_current=current
    )
    assert proof is not None
    calls = []

    class Transit:
        def _request(self, path, *, token, method='GET', payload=None):
            if method == 'GET':
                return 200, {'data': p.runtime_root}
            calls.append('sign')
            return 200, {
                'data': {
                    'signature': 'vault:v1:'
                    + base64.b64encode(keys['runtime'].sign(base64.b64decode(payload['input']))).decode()
                }
            }

    monkeypatch.setattr(key_service, 'acquire_worker_custody_token', lambda **kw: (Transit(), 'fixture'))
    monkeypatch.setattr(key_service, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(key_service, 'qualify_transit_public_key', lambda value, binding: value)
    if fault == 'wrong-authorization':
        proof = replace(proof, signature=b'x' * 64)
    elif fault == 'expired':
        now = split.observation.expires_at
    elif fault == 'owner-lost':
        owner_lost = True
    if fault is not None:
        with pytest.raises(ValueError):
            key_service.sign_split_result_key(
                p, pins, roots, split, prepared, proof, nonce='9' * 64, clock=lambda: now, read_current=current
            )
        assert calls == []
        return
    with pytest.raises(ValueError):
        key_service.sign_combined_result_key(
            p, pins, roots, split, prepared, proof, nonce='9' * 64, clock=lambda: now, read_current=current
        )
    receipt = key_service.sign_split_result_key(
        p, pins, roots, split, prepared, proof, nonce='9' * 64, clock=lambda: now, read_current=current
    )
    assert calls == ['sign']
    assert (
        key_service.authorize_combined_worker_start(
            p, pins, roots, split, receipt, keys['reviewer'], now=now, read_current=current
        )
        is None
    )
    ctx = fresh.CombinedFreshStartContext(
        split.mounted.binding,
        split.mounted.attempt,
        authority,
        split.mounted.reservation,
        split.offer,
        split.started_at,
        split.observation,
        receipt,
    )
    challenge = fresh.issue_fresh_start_challenge(ctx, nonce='8' * 64, reviewer=keys['reviewer'], now=now)
    assert challenge is not None
    response = worker.respond_fresh_start(
        ctx, challenge, expected_authority=authority, expected_attempt=split.mounted.attempt, now=now
    )
    assert fresh.verify_fresh_start_proof(
        ctx, response, expected_nonce='8' * 64, clock=lambda: now, read_current=current
    )


def test_legacy_and_split_receipt_authorizations_are_not_interchangeable(opened, monkeypatch):
    candidate, original, _, _, _ = opened
    _, p, pins, roots, _, _, _, keys = candidate
    now = original.observation.observed_at + timedelta(milliseconds=10)
    split = key_service.CombinedReceiptPreparationContext(
        original.mounted, original.offer, original.started_at, original.observation
    )

    def current():
        return original.mounted.attempt

    old = key_service.prepare_combined_result_key(
        p, pins, roots, original, issued_at=now, now=now, read_current=current
    )
    new = key_service.prepare_split_result_key(p, pins, roots, split, issued_at=now, now=now, read_current=current)
    assert old is not None and old == new
    old_proof = key_service.authorize_combined_result_key(
        p, pins, roots, original, old, keys['reviewer'], nonce='9' * 64, now=now, read_current=current
    )
    new_proof = key_service.authorize_split_result_key(
        p, pins, roots, split, new, keys['reviewer'], nonce='9' * 64, now=now, read_current=current
    )
    assert old_proof is not None and new_proof is not None and old_proof != new_proof
    native_calls = []

    def unexpected_custody(**kwargs):
        native_calls.append(kwargs)
        raise AssertionError('Cross-protocol proof must never acquire native custody')

    monkeypatch.setattr(key_service, 'acquire_worker_custody_token', unexpected_custody)
    with pytest.raises(ValueError):
        key_service.sign_split_result_key(
            p, pins, roots, split, new, old_proof, nonce='9' * 64, clock=lambda: now, read_current=current
        )
    with pytest.raises(ValueError):
        key_service.sign_combined_result_key(
            p, pins, roots, original, old, new_proof, nonce='9' * 64, clock=lambda: now, read_current=current
        )
    assert not native_calls

    from scripts.devcontainer.worker_combined_technical_key_transport import key_context_wire

    with pytest.raises(ValueError):
        key_context_wire(split)


def test_fresh_worker_refuses_mismatched_independent_authority_without_retry(opened):
    context, worker, keys = context_with_receipt(opened)
    now = context.offer_issued_at + timedelta(seconds=7)
    challenge = fresh.issue_fresh_start_challenge(context, nonce='9' * 64, reviewer=keys['reviewer'], now=now)
    assert challenge is not None
    assert (
        worker.respond_fresh_start(
            context, challenge, expected_authority=None, expected_attempt=context.attempt, now=now
        )
        is None
    )
    assert (
        worker.respond_fresh_start(
            context, challenge, expected_authority=context.authority, expected_attempt=context.attempt, now=now
        )
        is None
    )


@pytest.mark.parametrize(
    'fault',
    [None, 'receipt-drift', 'wrong-confirm-signature', 'wrong-start-fingerprint', 'expired-confirm', 'mount-drift'],
)
def test_mount_bound_worker_wire_and_authenticated_commit_confirmation(opened, fault):
    from app.infrastructure_automation import remote_combined_technical_fresh_worker_wire as wire
    from app.infrastructure_automation import remote_combined_technical_start_admission as ledger
    from app.platform_operations.jobs.fingerprint import payload_fingerprint

    candidate, original, worker, _, _ = opened
    session, _, _, _, request, authority, _, keys = candidate
    context, _, _ = context_with_receipt(opened)
    now = context.offer_issued_at + timedelta(seconds=6)
    args = dict(binding=context.binding, targets=request.target.targets, read_current=lambda: authority)
    with session.begin():
        reserved = ledger.stage_fresh_start_reservation(**args, context=context, nonce='9' * 64, clock=lambda: now)
    assert reserved is not None
    now += timedelta(seconds=1)
    challenge = fresh.issue_fresh_start_challenge(context, nonce=reserved.nonce, reviewer=keys['reviewer'], now=now)
    assert challenge is not None
    raw = wire.fresh_worker_challenge_wire(context, reserved, challenge)
    if fault == 'receipt-drift':
        raw = wire.fresh_worker_challenge_wire(
            replace(context, receipt_wire=context.receipt_wire + b' '), reserved, challenge
        )
    decoded = wire.decode_fresh_worker_challenge(
        raw, mounted=original.mounted, offer=context.offer, offer_issued_at=context.offer_issued_at, now=now
    )
    if fault == 'receipt-drift':
        assert decoded is None
        return
    assert decoded == (context, reserved, challenge)
    proof = worker.respond_fresh_start(
        decoded[0], decoded[2], expected_authority=authority, expected_attempt=context.attempt, now=now
    )
    assert proof is not None
    response = wire.fresh_worker_response_wire(proof)
    assert wire.decode_fresh_worker_response(response, context=context, challenge=challenge, now=now) == proof
    start = ledger.CombinedFreshWorkerStart(context, proof)
    with session.begin():
        started = ledger.stage_fresh_worker_start(**args, start=start, expected_reservation=reserved, clock=lambda: now)
    assert started is not None
    confirmation = wire.issue_fresh_worker_confirmation(start, reserved, started, reviewer=keys['reviewer'], now=now)
    assert confirmation is not None and confirmation.started.start_fingerprint == payload_fingerprint(
        ledger._fresh_start_record(start, reserved, now)
    )
    if fault == 'wrong-confirm-signature':
        confirmation = replace(confirmation, reviewer_signature=b'x' * 64)
    elif fault == 'wrong-start-fingerprint':
        confirmation = replace(confirmation, started=replace(started, start_fingerprint='8' * 64))
    elif fault == 'expired-confirm':
        now = challenge.expires_at
    elif fault == 'mount-drift':
        authority = None
    confirmation_raw = wire.fresh_worker_confirmation_wire(confirmation)
    observed = wire.decode_fresh_worker_confirmation(confirmation_raw, start=start, reservation=reserved, now=now)
    if fault in ('wrong-confirm-signature', 'wrong-start-fingerprint', 'expired-confirm'):
        assert observed is None
        return
    assert observed == confirmation
    accepted = worker.accept_fresh_start(
        observed, reservation=reserved, expected_authority=authority, expected_attempt=context.attempt, now=now
    )
    assert accepted is (fault is None)
    assert not worker.accept_fresh_start(
        observed, reservation=reserved, expected_authority=context.authority, expected_attempt=context.attempt, now=now
    )


@pytest.mark.parametrize('fault', [None, 'legacy-downgrade', 'mount-drift', 'wrong-confirmation'])
def test_fixed_fresh_worker_runtime_pipe_never_opens_material(opened, monkeypatch, fault):
    import json
    from datetime import UTC, datetime

    from test_remote_combined_technical_native_parent_4800 import FixtureChannel

    from app.infrastructure_automation import remote_combined_technical_fresh_worker_wire as wire
    from app.infrastructure_automation import remote_combined_technical_start_admission as ledger
    from app.infrastructure_automation.remote_combined_technical_lifecycle import lifecycle_statement
    from scripts.devcontainer import worker_combined_technical_runtime as runtime
    from scripts.devcontainer.worker_combined_technical_worker_client import CombinedWorkerClient

    candidate, original, _, _, _ = opened
    session, p, pins, roots, request, authority, _, keys = candidate
    mounted = original.mounted
    active = [mounted]
    calls = []
    monkeypatch.setattr(runtime, 'collect_combined_worker_result', lambda **kw: calls.append(kw))

    def clock():
        return datetime.now(UTC)

    ch = FixtureChannel(
        lambda r, w: runtime.run_combined_worker_protocol(
            mounted,
            reader=r,
            writer=w,
            expected_task_id=mounted.reservation.task_id,
            expected_connection_id=mounted.binding.connection_id,
            project=p.project,
            broker_public_sha256='a' * 64,
            source_path='/fixture',
            clock=clock,
            read_current_mount=lambda: active[0],
            prewarmed=True,
            split_receipt=True,
        )
    )
    try:
        client = CombinedWorkerClient(
            mounted,
            ch,
            project=p.project,
            broker_pin='a' * 64,
            binding_current=lambda: True,
            clock=clock,
            split_receipt=True,
        )
        client.ready()
        began, offer = client.offer()
        if fault == 'legacy-downgrade':
            ch.send({'kind': 'combined-start-confirmed', 'wire': '00'}, client.deadline)
            ch.thread.join(timeout=3)
            assert ch.status == 125 and not calls
            return
        observation = replace(
            original.observation,
            offer_key=offer.public_key,
            observed_at=clock(),
            signature=b'',
        )
        observation = replace(
            observation,
            signature=keys['observer'].sign(
                lifecycle_statement(
                    mounted.binding,
                    mounted.attempt,
                    observation,
                    observer_ref=authority.evidence.observer_authority_ref,
                )
            ),
        )
        prepared = key_service.prepare_split_result_key(
            p,
            pins,
            roots,
            key_service.CombinedReceiptPreparationContext(mounted, offer, began, observation),
            issued_at=clock(),
            now=clock(),
            read_current=lambda: mounted.attempt,
        )
        assert prepared is not None
        receipt = canonical_statement(
            {'payload': json.loads(prepared.statement), 'signature': keys['runtime'].sign(prepared.statement).hex()}
        )
        context = fresh.CombinedFreshStartContext(
            mounted.binding,
            mounted.attempt,
            authority,
            mounted.reservation,
            offer,
            began,
            observation,
            receipt,
        )
        args = dict(binding=mounted.binding, targets=request.target.targets, read_current=lambda: authority)
        with session.begin():
            reserved = ledger.stage_fresh_start_reservation(**args, context=context, nonce='9' * 64, clock=clock)
        assert reserved is not None
        challenge = fresh.issue_fresh_start_challenge(
            context, nonce=reserved.nonce, reviewer=keys['reviewer'], now=clock()
        )
        assert challenge is not None
        if fault == 'mount-drift':
            active[0] = None
            assert client.fresh_challenge(context, reserved, challenge) is None
            assert not calls
            return
        proof = client.fresh_challenge(context, reserved, challenge)
        assert proof is not None
        start = ledger.CombinedFreshWorkerStart(context, proof)
        with session.begin():
            started = ledger.stage_fresh_worker_start(**args, start=start, expected_reservation=reserved, clock=clock)
        assert started is not None
        confirmation = wire.issue_fresh_worker_confirmation(
            start, reserved, started, reviewer=keys['reviewer'], now=clock()
        )
        assert confirmation is not None
        if fault == 'wrong-confirmation':
            confirmation = replace(confirmation, reviewer_signature=b'x' * 64)
        assert client.confirm_fresh_start(start, reserved, confirmation) is (fault is None)
        if fault is None:
            assert ch.finish(client.deadline)
            assert client.phase == 'fresh-started-closed'
        assert not calls
    finally:
        ch.close()


@pytest.mark.parametrize('fault', [None, 'bad-worker-signature', 'wrong-acceptance-time', 'late-acceptance'])
def test_worker_signed_acceptance_required_before_canonical_material_currentness(opened, fault):
    from app.infrastructure_automation import remote_combined_technical_confirmed_start as confirm
    from app.infrastructure_automation import remote_combined_technical_controller as ctl
    from app.infrastructure_automation import remote_combined_technical_fresh_worker_wire as wire
    from app.infrastructure_automation import remote_combined_technical_start_admission as ledger

    candidate, original, worker, _, _ = opened
    session, _, _, _, request, authority, _, keys = candidate
    context, _, _ = context_with_receipt(opened)
    now = context.offer_issued_at + timedelta(seconds=6)
    args = dict(binding=context.binding, targets=request.target.targets, read_current=lambda: authority)
    with session.begin():
        reserved = ledger.stage_fresh_start_reservation(**args, context=context, nonce='9' * 64, clock=lambda: now)
    assert reserved is not None
    now += timedelta(seconds=1)
    challenge = fresh.issue_fresh_start_challenge(context, nonce=reserved.nonce, reviewer=keys['reviewer'], now=now)
    proof = worker.respond_fresh_start(
        context, challenge, expected_authority=authority, expected_attempt=context.attempt, now=now
    )
    start = ledger.CombinedFreshWorkerStart(context, proof)
    with session.begin():
        started = ledger.stage_fresh_worker_start(**args, start=start, expected_reservation=reserved, clock=lambda: now)
    assert started is not None
    confirmation = wire.issue_fresh_worker_confirmation(start, reserved, started, reviewer=keys['reviewer'], now=now)
    assert worker.accept_fresh_start(
        confirmation, reservation=reserved, expected_authority=authority, expected_attempt=context.attempt, now=now
    )
    if fault == 'late-acceptance':
        assert worker.prove_fresh_acceptance(now=challenge.expires_at) is None
        return
    acceptance = worker.prove_fresh_acceptance(now=now)
    assert acceptance is not None
    assert worker.prove_fresh_acceptance(now=now) is None
    if fault == 'bad-worker-signature':
        acceptance = replace(acceptance, signature=b'x' * 64)
    elif fault == 'wrong-acceptance-time':
        acceptance = replace(acceptance, accepted_at=challenge.expires_at)
    confirmed = confirm.ConfirmedFreshWorkerStart(start, reserved, confirmation, acceptance)
    # Historical worker start alone is not sufficient authority for material.
    with session.begin():
        assert ctl.current_combined_worker(**args, start=confirmed, now=now) is None
    with session.begin():
        result = confirm.stage_confirmed_fresh_start(**args, confirmed=confirmed, clock=lambda: now)
        assert (result is not None) is (fault is None)
    now = challenge.expires_at + timedelta(seconds=1)
    with session.begin():
        actual = ctl.current_combined_worker(**args, start=confirmed, now=now)
        assert (actual is not None) is (fault is None)
    if fault is None:
        assert actual.start_fingerprint == started.start_fingerprint
        assert type(actual) is ctl.CombinedStartedAttempt
        with session.begin():
            assert confirm.stage_confirmed_fresh_start(**args, confirmed=confirmed, clock=lambda: now) is None
        with session.begin():
            assert (
                ctl.current_combined_worker(
                    **args, start=replace(confirmed, acceptance=replace(acceptance, signature=b'x' * 64)), now=now
                )
                is None
            )
