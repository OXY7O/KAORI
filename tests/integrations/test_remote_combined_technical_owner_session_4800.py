"""One prepared protected role pair, full typed chain on disposable PostgreSQL."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native
from test_remote_combined_technical_material_4800 import _plan
from test_remote_combined_technical_owner_transport_4800 import candidate as candidate
from test_remote_combined_technical_replacement_owner_4800 import prepare_replacement_fixture
from test_remote_combined_technical_stream_4800 import _combined, _feed

from app.bootstrap import combined_technical_poststart_operator as post_operator
from app.bootstrap import combined_technical_request_operator as request_operator
from app.bootstrap import combined_technical_start_operator as start_operator
from app.bootstrap.combined_technical_owner_operator import admission_request_wire
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_combined_technical_material as material
from app.infrastructure_automation import remote_combined_technical_transport as worker_transport
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    CombinedLifecycleObservation,
    lifecycle_statement,
)
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedWorkerSession,
    combined_start_statement,
)
from app.models.job import JobExecution
from scripts.devcontainer import worker_combined_technical_key_delivery as key_service
from scripts.devcontainer import worker_combined_technical_owner_session as session_service
from scripts.devcontainer import worker_combined_technical_owner_transport as owner_transport
from scripts.devcontainer import worker_combined_technical_request_transport as request_transport
from scripts.devcontainer import worker_combined_technical_start_transport as start_transport
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_authority_observation import selected_ee_release
from scripts.devcontainer.worker_authority_principals import _encode
from scripts.devcontainer.worker_combined_technical_authority import MountedCombinedAuthority
from scripts.devcontainer.worker_combined_technical_parent import CombinedOpenedWorker
from scripts.devcontainer.worker_combined_technical_poststart_client import CombinedPostStartClient


def clock():
    return datetime.now(UTC)


@pytest.fixture
def pair(candidate, monkeypatch, request):
    db, p, pins, roots, req, authority, intent, keys = candidate
    reservation = CombinedLaunchReservation(str(uuid4()), '7' * 64)
    expected = req.decision.request.request_fingerprint

    def read_pins():
        return pins, roots

    from app.bootstrap import combined_technical_fresh_start_request as fresh_operator

    split = getattr(request, 'param', False)
    for module in (request_operator, start_operator, post_operator, fresh_operator):
        monkeypatch.setattr(module, 'read_protected_appointment', lambda **kw: p)
        monkeypatch.setattr(module, 'begin_security_review_transaction', lambda: db.begin())
        monkeypatch.setattr(module, 'review_combined_technical_source_candidate', lambda path: req.source)
    reviewer = session_service.CombinedOwnerRoleSession(
        p,
        reservation,
        expected,
        'reviewer',
        read_pins=read_pins,
        binding_current=lambda: True,
        clock=clock,
        split_receipt=split,
    )
    owner = session_service.CombinedOwnerRoleSession(
        p,
        reservation,
        expected,
        'owner',
        read_pins=read_pins,
        binding_current=lambda: True,
        clock=clock,
        split_receipt=split,
    )
    native_binding = ('1' * 64, '2' * 64, p.review_root, p.runtime_root)
    calls = []

    def exchange(op, body, timeout, nonce):
        calls.append((op, nonce))
        raw = session_service.session_request(op, nonce, body)
        result = (
            reviewer.accept(raw, reviewer=keys['reviewer'])
            if op in session_service._REVIEW
            else owner.accept(raw, native=native_binding)
        )
        row = json.loads(result)
        wire = bytes.fromhex(row['wire'])
        assert session_service.session_response(op, nonce, body, wire) == result
        return wire

    bound = BoundLedger(
        p.project,
        p.cluster,
        p.source_revision,
        p.source_revision,
        pins.image,
        '/workspace/kaori',
        p.connection_id,
        1,
        {
            'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
        },
        _encode(p),
        b'',
        b'',
        lambda: None,
    )
    captures = []
    projection = request_transport.collect_current_combined_request(
        bound,
        {'request_fingerprint': expected},
        clock=clock,
        exchange=exchange,
        capture_current=lambda nonce, raw: captures.append((nonce, raw)),
    )
    assert projection is not None and projection.decision == req.decision and len(captures) == 1
    n, w = captures[0]
    reviewer.bind_projection(w, n)
    owner.bind_projection(w, n)
    return candidate, reservation, reviewer, owner, bound, read_pins, exchange, calls


@pytest.mark.parametrize('fault', [None, 'consume-replay', 'foreign-launch', 'material-replay'])
def test_prepared_owner_pair_one_attempt_and_full_poststart_sequence(pair, monkeypatch, fault):
    candidate, reservation, reviewer, owner, bound, read_pins, exchange, calls = pair
    db, p, pins, roots, req, authority, intent, keys = candidate
    targets = req.target.targets
    raw = admission_request_wire('consume', intent.binding, targets, authority)
    staged = owner_transport.invoke_combined_admission_owner(
        bound, raw, read_pins=read_pins, clock=clock, exchange=exchange
    )
    assert staged.status == 'committed'
    attempt = staged.value
    read = admission_request_wire('read', intent.binding, targets, authority)
    assert (
        owner_transport.invoke_combined_admission_owner(
            bound, read, read_pins=read_pins, clock=clock, exchange=exchange
        ).value
        == attempt
    )
    if fault == 'consume-replay':
        assert (
            owner_transport.invoke_combined_admission_owner(
                bound, raw, read_pins=read_pins, clock=clock, exchange=exchange
            ).status
            == 'refused'
        )
        assert reviewer.closed
        return
    effective_reservation = replace(reservation, nonce='b' * 64) if fault == 'foreign-launch' else reservation
    began = clock()
    worker = CombinedWorkerSession(
        intent.binding, targets, effective_reservation.task_id, began, attempt.consumed.expires_at
    )
    offer = worker.offer()
    obs = CombinedLifecycleObservation(
        'created',
        effective_reservation,
        'c' * 64,
        selected_ee_release().config_digest,
        'd' * 64,
        offer.public_key,
        began,
        min(began + timedelta(seconds=60), attempt.consumed.expires_at),
        b'',
    )
    obs = replace(
        obs,
        signature=keys['observer'].sign(
            lifecycle_statement(intent.binding, attempt, obs, observer_ref=authority.evidence.observer_authority_ref)
        ),
    )
    context = key_service.CombinedKeyContext(
        MountedCombinedAuthority(authority, intent.binding, targets, attempt, effective_reservation), offer, began, obs
    )

    def current():
        result = owner_transport.invoke_combined_admission_owner(
            bound, read, read_pins=read_pins, clock=clock, exchange=exchange
        )
        return result.value if result.status == 'current' else None

    key_candidate = key_service.prepare_combined_result_key(
        p, pins, roots, context, issued_at=clock(), now=clock(), read_current=current
    )
    assert key_candidate is not None
    receipt = canonical_statement(
        {
            'payload': json.loads(key_candidate.statement),
            'signature': keys['runtime'].sign(key_candidate.statement).hex(),
        }
    )
    start = key_service.authorize_combined_worker_start(
        p, pins, roots, context, receipt, keys['reviewer'], now=clock(), read_current=current
    )
    assert start is not None
    raw = start_operator.start_owner_request_wire('start', intent.binding, targets, authority, attempt, start)
    started = start_transport.invoke_combined_start_owner(
        bound, raw, read_pins=read_pins, clock=clock, exchange=exchange
    )
    if fault == 'foreign-launch':
        assert started.status == 'refused' and reviewer.closed
        with db.begin():
            job = db.execute(
                select(JobExecution).where(JobExecution.public_id == intent.binding.job_public_id)
            ).scalar_one()
            assert job.status == 'queued'
        return
    assert started.status == 'committed'
    assert (
        start_transport.invoke_combined_start_owner(
            bound,
            start_operator.start_owner_request_wire('read-start', intent.binding, targets, authority, attempt, start),
            read_pins=read_pins,
            clock=clock,
            exchange=exchange,
        ).value
        == started.value
    )
    assert worker.accept_start(
        combined_start_statement(
            intent.binding, start.authority.task_id, start.authority, began, attempt.consumed.expires_at
        ),
        start.reviewer_signature,
        read_current=lambda: start.authority,
        now=clock(),
    )
    values = {'binding': intent.binding, 'targets': targets, 'read_current': lambda: authority}
    state = [authority, keys['runtime'], keys['reviewer']]
    prepare_replacement_fixture(db, values, state, clock(), attempt, started.value, monkeypatch)
    basis = start_operator.decode_start_owner_request(
        start_operator.start_owner_request_wire('read-start', intent.binding, targets, authority, attempt, start),
        p,
        read_pins=read_pins,
        now=clock(),
    )
    client = CombinedPostStartClient(bound, basis, started.value, read_pins=read_pins, exchange=exchange, clock=clock)
    opened = CombinedOpenedWorker(start, obs)
    replaced = client.replace(opened, started.value)
    assert replaced.status == 'committed' and client.read_replacement(opened) == replaced.value
    proof = replaced.value
    plan = _plan(values, proof, clock(), state)
    monkeypatch.setattr(material, 'resolve_current_combined_material_plan', lambda **kw: plan)
    monkeypatch.setattr(
        worker_transport,
        'resolve_deployment_authority',
        lambda scope, **kw: plan.native.deployment if scope == plan.native.deployment.scope else None,
    )
    marked = client.material(opened, proof)
    assert marked.status == 'committed' and client.read_material(opened) == (plan, marked.value)
    from app.infrastructure_automation.remote_combined_technical_broker import verify_combined_material_read_proof

    reviewer.read_broker_pin = lambda: '9' * 64
    nonce = uuid4().hex * 2
    current_proof = client.material_current_proof(opened, plan, marked.value, proof, broker_pin='9' * 64, nonce=nonce)
    assert current_proof is not None and verify_combined_material_read_proof(
        current_proof,
        binding=intent.binding,
        targets=targets,
        plan=plan,
        receipt=marked.value,
        replacement=proof,
        reviewer_key=p.reviewer_key,
        project=p.project,
        broker_public_sha256='9' * 64,
        nonce=nonce,
        now=clock(),
    )
    if fault == 'material-replay':
        assert (
            client.material_current_proof(opened, plan, marked.value, proof, broker_pin='9' * 64, nonce=nonce) is None
        )
        return
    second = uuid4().hex * 2
    assert (
        client.material_current_proof(opened, plan, marked.value, proof, broker_pin='9' * 64, nonce=second) is not None
    )

    wire = worker.finish(
        _feed(_combined()).finish(status='successful', rc=0), read_current=lambda: start.authority, clock=clock
    )
    removed = replace(
        obs,
        phase='removed',
        native_capture_ref='e' * 64,
        observed_at=clock(),
        expires_at=clock() + timedelta(seconds=40),
        signature=b'',
    )
    removed = replace(
        removed,
        signature=keys['observer'].sign(
            lifecycle_statement(
                intent.binding, attempt, removed, observer_ref=authority.evidence.observer_authority_ref
            )
        ),
    )
    result = client.commit_result(opened, marked.value, wire, removed)
    assert result.status == 'committed' and client.read_result(result.value).result_fingerprint == result.value
    assert reviewer.closed and owner.closed and client.closed
    assert all(
        len({n for op, n in calls if op == name}) == sum(op == name for op, n in calls)
        for name in {op for op, n in calls}
    )


def test_prepared_owner_job_public_pin_and_source_separation(pair):
    _, reservation, reviewer, owner, bound, _, _, _ = pair
    commands = [
        session_service.prewarmed_owner_job(bound, reservation, reviewer.request_fingerprint, role)
        for role in ('reviewer', 'owner')
    ]
    for command in commands:
        assert command[0] == 'create' and '--read-only' in command and '--rm' not in command
        assert any('/runtime-authority-input/public-pins.json' in x and 'readonly' in x for x in command)
        assert not any('worker-authority-custody/' in x for x in command)
    assert any('/combined-broker-public/public.pem' in x and 'readonly' in x for x in commands[0])
    assert any('/combined-broker-public/public-pin' in x and 'readonly' in x for x in commands[0])
    assert not any('ssh-material-broker/identity.pem' in x for x in commands[0])
    assert any('/principal-role/identity.pem' in x for x in commands[0]) and not any(
        'setup-db' in x for x in commands[0]
    )
    assert any('/setup-db/postgresql-runtime.json' in x for x in commands[1]) and not any(
        '/principal-role/identity.pem' in x for x in commands[1]
    )


def test_prepared_v4_owner_pipe_bounded_large_frame_does_not_change_legacy_cap():
    import subprocess
    import sys

    from scripts.devcontainer.worker_combined_technical_owner_session_client import CombinedOwnerPipe
    from scripts.devcontainer.worker_result_process import ResultPipe

    process = subprocess.Popen(
        [
            sys.executable,
            '-c',
            'import sys; x=sys.stdin.buffer.readline(); sys.stdout.buffer.write(x); sys.stdout.buffer.flush()',
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        with pytest.raises(ValueError):
            ResultPipe(process, frame_max=session_service.MAX_FRAME)
        pipe = CombinedOwnerPipe(process)
        frame = {'wire': 'a' * 500000}
        deadline = clock() + timedelta(seconds=10)
        pipe.send(frame, deadline)
        assert pipe.receive(deadline) == frame
        assert pipe.finish(deadline)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.mark.parametrize('pair', [True], indirect=True)
@pytest.mark.parametrize(
    'fault', [None, 'reserve-response-drift', 'legacy-fallback', 'confirm-replay', 'accept-replay', 'terminal-archive']
)
def test_prepared_split_owner_pair_challenge_and_confirm(pair, fault, monkeypatch, native):
    from app.bootstrap import combined_technical_fresh_start_request as fresh_operator
    from app.infrastructure_automation import remote_combined_technical_fresh_worker_wire as fresh_wire
    from app.infrastructure_automation.remote_combined_technical_start_admission import CombinedFreshWorkerStart
    from app.infrastructure_automation.remote_combined_technical_start_proof import CombinedFreshStartContext
    from scripts.devcontainer import worker_combined_technical_fresh_owner_transport as fresh_owner

    candidate, reservation, reviewer, owner, bound, read_pins, exchange, calls = pair
    db, p, pins, roots, req, authority, intent, keys = candidate
    targets = req.target.targets
    staged = owner_transport.invoke_combined_admission_owner(
        bound,
        admission_request_wire('consume', intent.binding, targets, authority),
        read_pins=read_pins,
        clock=clock,
        exchange=exchange,
    )
    assert staged.status == 'committed'
    attempt = staged.value
    began = clock()
    worker = CombinedWorkerSession(intent.binding, targets, reservation.task_id, began, attempt.consumed.expires_at)
    offer = worker.offer()
    obs = CombinedLifecycleObservation(
        'created',
        reservation,
        'c' * 64,
        selected_ee_release().config_digest,
        'd' * 64,
        offer.public_key,
        began,
        min(began + timedelta(seconds=60), attempt.consumed.expires_at),
        b'',
    )
    obs = replace(
        obs,
        signature=keys['observer'].sign(
            lifecycle_statement(intent.binding, attempt, obs, observer_ref=authority.evidence.observer_authority_ref)
        ),
    )
    mounted = MountedCombinedAuthority(authority, intent.binding, targets, attempt, reservation)
    key_context = key_service.CombinedReceiptPreparationContext(mounted, offer, began, obs)
    value = key_service.prepare_split_result_key(
        p, pins, roots, key_context, issued_at=clock(), now=clock(), read_current=lambda: attempt
    )
    assert value is not None
    receipt = canonical_statement(
        {'payload': json.loads(value.statement), 'signature': keys['runtime'].sign(value.statement).hex()}
    )
    context = CombinedFreshStartContext(intent.binding, attempt, authority, reservation, offer, began, obs, receipt)
    if fault == 'legacy-fallback':
        legacy_context = key_service.CombinedKeyContext(mounted, offer, began, obs)
        legacy = key_service.authorize_combined_worker_start(
            p, pins, roots, legacy_context, receipt, keys['reviewer'], now=clock(), read_current=lambda: attempt
        )
        assert legacy is not None
        assert (
            start_transport.invoke_combined_start_owner(
                bound,
                start_operator.start_owner_request_wire('start', intent.binding, targets, authority, attempt, legacy),
                read_pins=read_pins,
                clock=clock,
                exchange=exchange,
            ).status
            == 'refused'
        )
        assert reviewer.closed
        return
    captures = []
    reserve_body = fresh_operator.fresh_owner_request_wire('reserve', context, targets, nonce='9' * 64)
    reserved = fresh_owner.invoke_fresh_owner(
        bound,
        reserve_body,
        read_pins=read_pins,
        clock=clock,
        exchange=exchange,
        capture_committed=lambda n, raw: captures.append((n, raw)),
    )
    assert reserved.status == 'committed' and len(captures) == 1
    nonce, reply = captures.pop()
    if fault == 'reserve-response-drift':
        reply = reply + b' '
    review_body = fresh_owner.fresh_review_frame('challenge', reserve_body, nonce, reply)
    if fault == 'reserve-response-drift':
        with pytest.raises(ValueError):
            exchange('combined-fresh-challenge-review', review_body, 20, '4' * 64)
        assert reviewer.closed
        return
    challenge_wire = exchange('combined-fresh-challenge-review', review_body, 20, '4' * 64)
    challenge = fresh_wire.decode_fresh_worker_challenge(
        challenge_wire, mounted=mounted, offer=offer, offer_issued_at=began, now=clock()
    )
    assert challenge is not None and challenge[1] == reserved.value
    response = worker.respond_fresh_start(
        context, challenge[2], expected_authority=authority, expected_attempt=attempt, now=clock()
    )
    assert response is not None
    body = fresh_operator.fresh_owner_request_wire(
        'start', context, targets, nonce=reserved.value.nonce, reservation=reserved.value, proof=response
    )
    started = fresh_owner.invoke_fresh_owner(
        bound,
        body,
        read_pins=read_pins,
        clock=clock,
        exchange=exchange,
        capture_committed=lambda n, raw: captures.append((n, raw)),
    )
    assert started.status == 'committed' and len(captures) == 1
    nonce, reply = captures.pop()
    review_body = fresh_owner.fresh_review_frame('confirm', body, nonce, reply)
    confirmed_wire = exchange('combined-fresh-confirm-review', review_body, 20, '5' * 64)
    confirmation = fresh_wire.decode_fresh_worker_confirmation(
        confirmed_wire, start=CombinedFreshWorkerStart(context, response), reservation=reserved.value, now=clock()
    )
    assert confirmation is not None and confirmation.started == started.value
    assert worker.accept_fresh_start(
        confirmation, reservation=reserved.value, expected_authority=authority, expected_attempt=attempt, now=clock()
    )
    if fault == 'confirm-replay':
        with pytest.raises(ValueError):
            exchange('combined-fresh-confirm-review', review_body, 20, '6' * 64)
        assert reviewer.closed
        return
    from app.infrastructure_automation.remote_combined_technical_confirmed_start import ConfirmedFreshWorkerStart
    from app.infrastructure_automation.remote_combined_technical_controller import current_combined_worker

    accepted = worker.prove_fresh_acceptance(now=clock())
    assert accepted is not None
    confirmed = ConfirmedFreshWorkerStart(
        CombinedFreshWorkerStart(context, response), reserved.value, confirmation, accepted
    )
    with db.begin():
        assert (
            current_combined_worker(
                binding=context.binding, targets=targets, read_current=lambda: authority, start=confirmed, now=clock()
            )
            is None
        )
    confirm_body = fresh_operator.fresh_owner_request_wire(
        'confirm',
        context,
        targets,
        nonce=reserved.value.nonce,
        reservation=reserved.value,
        proof=response,
        confirmation=confirmation,
        acceptance=accepted,
    )
    committed = fresh_owner.invoke_fresh_owner(bound, confirm_body, read_pins=read_pins, clock=clock, exchange=exchange)
    assert committed.status == 'committed'
    with db.begin():
        actual = current_combined_worker(
            binding=context.binding, targets=targets, read_current=lambda: authority, start=confirmed, now=clock()
        )
        assert actual == committed.value and actual.start_fingerprint == started.value.start_fingerprint
    if fault == 'accept-replay':
        assert (
            fresh_owner.invoke_fresh_owner(
                bound, confirm_body, read_pins=read_pins, clock=clock, exchange=exchange
            ).status
            == 'refused'
        )
        assert reviewer.closed
        return

    values = {'binding': intent.binding, 'targets': targets, 'read_current': lambda: authority}
    state = [authority, keys['runtime'], keys['reviewer']]
    prepare_replacement_fixture(db, values, state, clock(), attempt, committed.value, monkeypatch)
    basis = post_operator.fresh_poststart_basis(confirmed, targets)
    client = CombinedPostStartClient(
        bound,
        basis,
        committed.value,
        read_pins=read_pins,
        exchange=exchange,
        clock=clock,
        capture_terminal=fault == 'terminal-archive',
    )
    opened = CombinedOpenedWorker(confirmed, obs)
    assert client.read_started(opened) == committed.value
    replaced = client.replace(opened, committed.value)
    assert replaced.status == 'committed' and client.read_replacement(opened) == replaced.value
    proof = replaced.value
    plan = _plan(values, proof, clock(), state)
    monkeypatch.setattr(material, 'resolve_current_combined_material_plan', lambda **kw: plan)
    monkeypatch.setattr(
        worker_transport,
        'resolve_deployment_authority',
        lambda scope, **kw: plan.native.deployment if scope == plan.native.deployment.scope else None,
    )
    marked = client.material(opened, proof)
    assert marked.status == 'committed' and client.read_material(opened) == (plan, marked.value)
    from app.infrastructure_automation.remote_combined_technical_broker import verify_combined_material_read_proof

    reviewer.read_broker_pin = lambda: '9' * 64
    nonce = uuid4().hex * 2
    current_proof = client.material_current_proof(opened, plan, marked.value, proof, broker_pin='9' * 64, nonce=nonce)
    assert current_proof is not None and verify_combined_material_read_proof(
        current_proof,
        binding=intent.binding,
        targets=targets,
        plan=plan,
        receipt=marked.value,
        replacement=proof,
        reviewer_key=p.reviewer_key,
        project=p.project,
        broker_public_sha256='9' * 64,
        nonce=nonce,
        now=clock(),
    )
    result_wire = worker.finish(
        _feed(_combined()).finish(status='successful', rc=0), read_current=lambda: confirmed.authority, clock=clock
    )
    assert result_wire is not None
    removed = replace(
        obs,
        phase='removed',
        native_capture_ref='e' * 64,
        observed_at=clock(),
        expires_at=clock() + timedelta(seconds=40),
        signature=b'',
    )
    removed = replace(
        removed,
        signature=keys['observer'].sign(
            lifecycle_statement(
                intent.binding, attempt, removed, observer_ref=authority.evidence.observer_authority_ref
            )
        ),
    )
    result = client.commit_result(opened, marked.value, result_wire, removed)
    assert result.status == 'committed' and client.read_result(result.value).result_fingerprint == result.value
    assert reviewer.closed and owner.closed and client.closed
    if fault != 'terminal-archive':
        assert client.terminal_review_request is None
    if fault == 'terminal-archive':
        from app.bootstrap import combined_terminal_review_archive as archive
        from app.infrastructure_automation.source import AutomationPilotDenied
        from scripts.devcontainer.worker_combined_technical_poststart_transport import prove_poststart_owner

        # This is the current split receipt / fresh proof-start path, not the
        # legacy launch. Historical archive read after expiry must revalidate
        # the separate worker acceptance marker and never reopen material.
        raw = post_operator.poststart_request_wire(
            'read-result',
            basis,
            committed.value,
            replacement_proof=proof,
            receipt=marked.value,
            result_wire=result_wire,
            removed=removed,
        )
        assert client.terminal_review_request == raw
        from scripts.devcontainer import combined_completed_review_archive as completed
        from scripts.devcontainer.combined_source_review_archive import _encode_source_review_archive

        source_wire = _encode_source_review_archive(p, req, native[6], intent.binding)
        captured = completed.CapturedCompletedReview(
            intent.binding, result.value, source_wire, client.terminal_review_request
        )
        assert captured.execution_authorized is False
        later = attempt.consumed.expires_at + timedelta(seconds=1)

        class HistoricalClock:
            @staticmethod
            def now(zone):
                return later

        monkeypatch.setattr(post_operator, 'datetime', HistoricalClock)

        def no_material(*args, **kw):
            raise AssertionError('archive read cannot reopen material')

        monkeypatch.setattr(material, 'resolve_current_combined_material_plan', no_material)
        nonce = uuid4().hex * 2
        reviewer_proof = prove_poststart_owner(
            p, keys['reviewer'], raw=raw, nonce=nonce, now=later, read_pins=read_pins
        )
        assert reviewer_proof is not None
        inputs = dict(
            p=p,
            verified_native=('1' * 64, '2' * 64, p.review_root, p.runtime_root),
            binding=intent.binding,
            result_fingerprint=result.value,
            reviewer=reviewer_proof,
            nonce=nonce,
            read_pins=read_pins,
            clock=lambda: later,
        )
        evidence = archive.prepare_terminal_archive(raw, **inputs)
        readback = archive.verify_terminal_archive(evidence, **inputs)
        assert readback.result_fingerprint == result.value
        assert (
            readback.full_preflight_verified
            is readback.remote_cessation_verified
            is readback.execution_authorized
            is False
        )
        # Neither archived evidence nor old acceptance may be converted into a
        # new write, and the currently committed exact attempt is unchanged.
        write_raw = post_operator.poststart_request_wire(
            'result',
            basis,
            committed.value,
            replacement_proof=proof,
            receipt=marked.value,
            result_wire=result_wire,
            removed=removed,
        )
        with pytest.raises(AutomationPilotDenied):
            archive.prepare_terminal_archive(write_raw, **inputs)
        assert not db.in_transaction()
        from scripts.devcontainer import combined_completed_review_archive_transport as archive_transport

        restricted = archive_transport.prove_archive_owner(
            p, keys['reviewer'], raw=raw, nonce=nonce, now=later, read_pins=read_pins
        )
        assert restricted == reviewer_proof
        assert (
            archive_transport.prove_archive_owner(
                p, keys['reviewer'], raw=write_raw, nonce=nonce, now=later, read_pins=read_pins
            )
            is None
        )
        assert (
            archive_transport.prove_archive_owner(
                p, keys['observer'], raw=raw, nonce=nonce, now=later, read_pins=read_pins
            )
            is None
        )
        with pytest.raises(ValueError):
            archive_transport.archive_owner_packet(write_raw, source_wire, restricted)
        # Actual combined archive delivery on the disposable nonroot owner
        # mount after the original attempt expiry, never another live action.
        import os
        import re
        from pathlib import Path

        if volume := os.environ.get('KAORI_QA_SOURCE_ARCHIVE_VOLUME'):
            from scripts.devcontainer import combined_terminal_review_archive_delivery as storage
            from scripts.devcontainer import worker_authority_principals as principals

            assert re.fullmatch(r'kaori-source-fixture-[0-9a-f]{12}', volume)
            assert p.connection_id == 1
            monkeypatch.setattr(storage, 'VOLUME', volume)
            generated = Path('/run/kaori/fixture-appointment-writer/appointment.json')
            generated.write_bytes(principals._encode(p))
            generated.chmod(0o600)
            args = {k: v for k, v in inputs.items() if k not in ('binding', 'result_fingerprint')}
            bad = replace(captured, source_wire=canonical_statement({'invalid': True}))

            def publish(source):
                packet = archive_transport.archive_owner_packet(raw, source, restricted)
                wire = archive_transport.execute_archive_owner(
                    p, inputs['verified_native'], nonce=nonce, raw=packet, read_pins=read_pins, clock=lambda: later
                )
                assert b'request' not in wire and b'wire' not in wire and b'reviewer' not in wire
                outcome = archive_transport.decode_archive_outcome(wire, p=p, nonce=nonce, packet=packet)
                assert outcome is not None
                assert archive_transport.decode_archive_outcome(wire, p=p, nonce='0' * 64, packet=packet) is None
                return outcome

            partial = publish(bad.source_wire)
            assert partial.status == 'review-pending' and partial.terminal_recorded is True
            assert partial.source_recorded is False
            result_archive = publish(captured.source_wire)
            assert result_archive.status == 'recorded'
            assert result_archive.terminal_recorded is result_archive.source_recorded is True
            assert result_archive.full_preflight_verified is result_archive.execution_authorized is False
            observed = completed.verify_completed_review_archive(
                binding=intent.binding, result_fingerprint=result.value, **args
            )
            assert observed.status == 'recorded'
            assert observed.terminal_fingerprint == result_archive.terminal_fingerprint
            assert observed.source_fingerprint == result_archive.source_fingerprint
            read_packet = archive_transport.archive_reader_packet(raw, restricted)
            read_wire = archive_transport.execute_archive_reader(
                p, inputs['verified_native'], nonce=nonce, raw=read_packet, read_pins=read_pins, clock=lambda: later
            )
            assert archive_transport.decode_archive_outcome(read_wire, p=p, nonce=nonce, packet=read_packet) == observed
            refused_wire = archive_transport.execute_archive_reader(
                p,
                inputs['verified_native'],
                nonce=nonce,
                raw=archive_transport.archive_owner_packet(raw, source_wire, restricted),
                read_pins=read_pins,
                clock=lambda: later,
            )
            assert json.loads(refused_wire)['status'] == 'review-pending'
            assert not db.in_transaction()
            from app.models.integration import IntegrationInstance
            from scripts.devcontainer import combined_latest_terminal_review as latest

            with db.begin():
                db.get(IntegrationInstance, p.connection_id).environment = 'development'
            selection = latest.read_latest_terminal_archive_request(
                **{k: v for k, v in args.items() if k not in ('reviewer', 'nonce')}
            )
            selected = completed.verify_latest_completed_review_archive(selection, **args)
            assert selected.pointer.binding == intent.binding
            assert selected.archive == observed
            assert selected.full_preflight_verified is selected.source_ee_admission_verified is False
            with db.begin():
                db.add(
                    JobExecution(
                        job_type='infrastructure_automation',
                        operation='automation_kubespray_combined_technical_preflight',
                        integration_type='configuration_automation',
                        integration_instance_id=p.connection_id,
                        requested_by_user_id=intent.binding.actor_id,
                        workload_class='validation',
                        queue_name='automation',
                        status='failed',
                        deduplication_key='fixture-newer-source-' + intent.binding.attempt_nonce,
                        parameter_fingerprint='0' * 64,
                        created_at=later,
                        queued_at=later,
                        completed_at=later,
                    )
                )
            # Genuine historical evidence remains readable but cannot replace a newer failed attempt.
            assert (
                completed.verify_completed_review_archive(
                    binding=intent.binding, result_fingerprint=result.value, **args
                )
                == observed
            )
            with pytest.raises(ValueError):
                completed.verify_latest_completed_review_archive(selection, **args)
