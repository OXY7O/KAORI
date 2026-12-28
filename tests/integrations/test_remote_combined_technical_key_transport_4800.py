"""Prewarmed v4 key custody wire: real disposable current owner, synthetic native role."""

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native
from test_remote_combined_technical_key_owner_4800 import opened as opened
from test_remote_combined_technical_owner_transport_4800 import candidate as candidate

from scripts.devcontainer import worker_combined_technical_key_delivery as key_service
from scripts.devcontainer import worker_combined_technical_key_transport as transport


def clock():
    return datetime.now(UTC)


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'foreign-reservation',
        'bad-authorization',
        'wrong-current-nonce',
        'replay-current',
        'current-owner-lost',
        'post-sign-current-lost',
        'binding-drift',
    ],
)
def test_prewarmed_combined_custody_no_sign_before_exact_fresh_proofs(opened, monkeypatch, fault):
    candidate, context, _, current, _ = opened
    _, p, pins, roots, req, authority, intent, keys = candidate
    reservation = context.mounted.reservation
    value = key_service.prepare_combined_result_key(
        p, pins, roots, context, issued_at=clock(), now=clock(), read_current=current
    )
    proof = key_service.authorize_combined_result_key(
        p, pins, roots, context, value, keys['reviewer'], nonce='9' * 64, now=clock(), read_current=current
    )
    assert proof is not None
    if fault == 'bad-authorization':
        proof = replace(proof, signature=b'0' * 64)
    approved = transport.ApprovedCombinedResultKey(context, value, proof)
    raw = transport.approved_key_wire(approved)
    if fault == 'foreign-reservation':
        reservation = replace(reservation, nonce='0' * 64)
    calls = []
    out = []
    nonces = []

    class Transit:
        def _request(self, path, *, token, method='GET', payload=None):
            _, _, mount, key = key_service.worker_custody_contract(p.project, 'measurement')
            assert token == 'fixture'
            if method == 'GET':
                assert path == f'/v1/{mount}/keys/{key}'
                return 200, {'data': p.runtime_root}
            assert path == f'/v1/{mount}/sign/{key}' and payload['key_version'] == 1
            statement = base64.b64decode(payload['input'])
            assert statement == value.statement
            calls.append('sign')
            return 200, {
                'data': {'signature': 'vault:v1:' + base64.b64encode(keys['runtime'].sign(statement)).decode()}
            }

    def acquire(**kw):
        assert kw == {
            'project': p.project,
            'purpose': 'measurement',
            'cluster_id': p.cluster,
            'expected_public_sha256': p.measurement_identity_ref,
        }
        calls.append('token')
        return Transit(), 'fixture'

    monkeypatch.setattr(key_service, 'acquire_worker_custody_token', acquire)
    monkeypatch.setattr(key_service, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(key_service, 'qualify_transit_public_key', lambda value, binding: value)
    if fault == 'replay-current':
        monkeypatch.setattr(transport.secrets, 'token_hex', lambda count: '1' * 64)

    class Pipe:
        reads = 0

        def readline(self, maximum):
            self.reads += 1
            if self.reads == 1:
                assert out[0]['schema'] == 'kaori.automation.combined_result_key_role_ready.v1'
                assert calls == []
                return raw + b'\n'
            challenge = out[-1]
            assert challenge['schema'] == 'kaori.automation.combined_result_key_current_challenge.v1'
            assert challenge['context_ref'] == transport.current_attempt_ref(p, context)
            nonce = challenge['nonce']
            nonces.append(nonce)
            if fault == 'current-owner-lost' or fault == 'post-sign-current-lost' and len(nonces) == 3:
                return b''
            if fault == 'wrong-current-nonce':
                nonce = '0' * 64
            proof = transport.confirm_current_attempt(
                p, pins, roots, context, keys['reviewer'], nonce=nonce, now=clock(), read_current=current
            )
            assert proof is not None
            return transport.current_attempt_response(nonce, proof) + b'\n'

        def write(self, raw):
            out.append(json.loads(bytes(raw)))
            return len(raw)

        def flush(self):
            pass

    pipe = Pipe()

    def binding_current():
        return not (fault == 'binding-drift' and len(out) > 0)

    if fault is None:
        transport.serve_prewarmed_combined_custody(
            p, pins, roots, reservation, pipe, pipe, binding_current=binding_current, clock=clock
        )
        assert calls == ['token', 'sign']
        assert len(nonces) == 3 and len(set(nonces)) == 3
        result = out[-1]
        assert result['schema'] == 'kaori.automation.combined_result_key_signed.v1'
        receipt = bytes.fromhex(result['receipt'])
        assert (
            key_service.authorize_combined_worker_start(
                p, pins, roots, context, receipt, keys['reviewer'], now=clock(), read_current=current
            )
            is not None
        )
    else:
        with pytest.raises(ValueError):
            transport.serve_prewarmed_combined_custody(
                p, pins, roots, reservation, pipe, pipe, binding_current=binding_current, clock=clock
            )
        assert calls == ['token', 'sign'] if fault == 'post-sign-current-lost' else 'sign' not in calls
        if fault not in ('replay-current', 'post-sign-current-lost'):
            assert 'token' not in calls
        assert not any(x.get('schema') == 'kaori.automation.combined_result_key_signed.v1' for x in out)


def test_combined_prewarm_custody_command_has_no_db_reviewer_or_writer(opened):
    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
    from scripts.devcontainer.worker_authority_principals import _encode

    candidate, context, _, _, _ = opened
    _, p, pins, _, _, _, _, _ = candidate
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
        lambda: None,
    )
    command = transport.combined_key_custody_job(bound, context.mounted.reservation)
    assert command[0] == 'create' and '--rm' not in command and '--read-only' in command
    assert '--privileged' not in command and '--cap-add' not in command
    assert any('/worker-authority-custody/measurement.pem' in x and 'readonly' in x for x in command)
    assert any('/runtime-authority-input/public-pins.json' in x and 'readonly' in x for x in command)
    assert not any('setup-db' in x or 'principal-role/identity.pem' in x or '/issuer-authority' in x for x in command)
    assert context.mounted.reservation.nonce in command


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'reused-owner-reply',
        'reviewer-fault',
        'deadline-before-sign',
        'deadline-before-start',
        'split-positive',
        'split-replay',
    ],
)
def test_complete_prepared_key_pair_reads_real_current_owner_each_phase(opened, monkeypatch, fault):
    from queue import Empty, Queue
    from threading import Thread

    from scripts.devcontainer import worker_combined_technical_owner_transport as owner_transport
    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
    from scripts.devcontainer.worker_authority_principals import _encode
    from scripts.devcontainer.worker_ledger_transport import encode_read_proof

    candidate, context, _, _, _ = opened
    session, p, pins, roots, req, authority, intent, keys = candidate
    split = fault in ('split-positive', 'split-replay')
    if split:
        import time
        from datetime import timedelta

        time.sleep(max(0, (context.started_at + timedelta(seconds=6) - clock()).total_seconds()))
        context = key_service.CombinedReceiptPreparationContext(
            context.mounted, context.offer, context.started_at, context.observation
        )
    reservation = context.mounted.reservation
    calls = []
    errors = []
    owner_reads = []
    deadline_reached = False

    def test_clock():
        return key_service._deadline(context) if deadline_reached else clock()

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
        lambda: None,
    )

    def read_pins():
        return pins, roots

    def exchange(op, body, timeout, nonce):
        if op == 'combined-owner-prove':
            proof = owner_transport.prove_admission_owner(
                p, keys['reviewer'], raw=body, nonce=nonce, now=test_clock(), read_pins=read_pins
            )
            assert proof is not None
            return encode_read_proof(proof)
        assert op == 'combined-owner-run'
        return owner_transport.execute_admission_owner(
            p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root), nonce=nonce, raw=body, read_pins=read_pins
        )

    def read_owner():
        nonlocal deadline_reached
        if fault in ('reused-owner-reply', 'split-replay') and owner_reads:
            return owner_reads[0]
        reply = transport.collect_current_key_owner_reply(
            bound, context, read_pins=read_pins, clock=test_clock, exchange=exchange
        )
        assert reply is not None
        owner_reads.append(reply)
        if (fault == 'deadline-before-sign' and len(owner_reads) == 2) or (
            fault == 'deadline-before-start' and len(owner_reads) == 5
        ):
            deadline_reached = True
        return reply

    reviewer = transport.CombinedKeyReviewerSession(
        p,
        pins,
        roots,
        reservation,
        keys['reviewer'],
        binding_current=lambda: True,
        clock=test_clock,
        split_receipt=split,
    )

    def review(raw):
        if fault == 'reviewer-fault' and reviewer.phase == 1:
            return b'{}'
        return reviewer.accept(raw)

    class Endpoint:
        def __init__(self, incoming, outgoing):
            self.incoming = incoming
            self.outgoing = outgoing

        def readline(self, maximum):
            try:
                return self.incoming.get(timeout=2)[:maximum]
            except Empty:
                return b''

        def write(self, raw):
            self.outgoing.put(bytes(raw))
            return len(raw)

        def flush(self):
            pass

    incoming = Queue()
    outgoing = Queue()
    custody = Endpoint(incoming, outgoing)
    parent = Endpoint(outgoing, incoming)

    def serve():
        try:
            transport.serve_prewarmed_combined_custody(
                p,
                pins,
                roots,
                reservation,
                custody,
                custody,
                binding_current=lambda: True,
                clock=test_clock,
                split_receipt=split,
            )
        except Exception as exc:
            errors.append(type(exc).__name__)

    thread = Thread(target=serve, daemon=True)
    thread.start()
    try:
        assert transport._line(parent) == transport.prewarmed_ready(reservation, split_receipt=split)
        pair = transport.run_prepared_split_key_pair if split else transport.run_prepared_key_pair
        start = pair(
            p,
            pins,
            roots,
            context,
            reviewer_exchange=review,
            custody_reader=parent,
            custody_writer=parent,
            read_owner=read_owner,
            binding_current=lambda: True,
            clock=test_clock,
        )
    finally:
        incoming.put(b'')
        thread.join(timeout=3)
    assert not thread.is_alive()
    if fault == 'split-positive':
        assert type(start) is bytes
        assert calls == ['sign'] and len(owner_reads) == 4 and len({x[0] for x in owner_reads}) == 4
        assert reviewer.closed and not errors and not session.in_transaction()
        assert clock() > context.started_at + timedelta(seconds=5)
        assert (
            key_service.authorize_combined_worker_start(
                p,
                pins,
                roots,
                context,
                start,
                keys['reviewer'],
                now=clock(),
                read_current=lambda: context.mounted.attempt,
            )
            is None
        )
        with pytest.raises(ValueError):
            reviewer.accept(b'{}')
    elif fault is None:
        assert start is not None and start.observation == context.observation
        assert calls == ['sign'] and len(owner_reads) == 5 and len({x[0] for x in owner_reads}) == 5
        assert reviewer.closed and not errors and not session.in_transaction()
        with pytest.raises(ValueError):
            reviewer.accept(b'{}')
    elif fault == 'deadline-before-start':
        assert start is None and calls == ['sign'] and len(owner_reads) == 5
        assert not session.in_transaction()
    elif fault == 'deadline-before-sign':
        assert start is None and calls == [] and len(owner_reads) == 2 and errors
        assert not session.in_transaction()
    else:
        assert start is None and calls == [] and errors


def test_prepared_reviewer_role_has_no_native_custody_or_db(opened):
    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
    from scripts.devcontainer.worker_authority_principals import _encode

    candidate, context, _, _, _ = opened
    _, p, pins, _, _, _, _, _ = candidate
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
        lambda: None,
    )
    command = transport.combined_key_reviewer_job(bound, context.mounted.reservation)
    assert command[0] == 'create' and '--rm' not in command and '--read-only' in command and 'none' in command
    assert any('/principal-role/identity.pem' in x and 'readonly' in x for x in command)
    assert not any('setup-db' in x or 'worker-authority-custody/' in x or 'INTEGRATION_OPENBAO' in x for x in command)


@pytest.mark.parametrize('role', ['reviewer', 'measurement-custody'])
def test_native_entrypoint_never_crosses_role_boundary(opened, monkeypatch, role):
    import signal
    import sys
    from types import SimpleNamespace

    from scripts.devcontainer import (
        worker_attachment_install,
        worker_combined_technical_owner_transport,
        worker_ledger_transport,
    )

    candidate, context, _, _, _ = opened
    _, p, pins, roots, _, _, _, keys = candidate
    reservation = context.mounted.reservation

    class Mount:
        def __init__(self, present):
            self.present = present

        def exists(self):
            return self.present

        def __str__(self):
            return '/run/kaori/principal-role/identity.pem'

    monkeypatch.setattr(worker_ledger_transport, '_DB', Mount(False))
    monkeypatch.setattr(worker_ledger_transport, '_KEY', Mount(role == 'reviewer'))
    monkeypatch.setattr(worker_ledger_transport, '_role_key', lambda: keys['reviewer'])
    raw = transport.canonical_statement(
        {'project': p.project, 'cluster': p.cluster, 'source': p.source_revision, 'image': pins.image}
    )
    monkeypatch.setattr(worker_attachment_install, '_read_public', lambda name: raw)
    monkeypatch.setattr(
        worker_ledger_transport, '_context', lambda *args: (p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root))
    )
    monkeypatch.setattr(
        worker_combined_technical_owner_transport, 'read_native_owner_pins', lambda *args: (pins, roots)
    )
    monkeypatch.setattr(transport.os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(transport.os, 'getegid', lambda: 1000)
    monkeypatch.setattr(transport.os, 'statvfs', lambda path: SimpleNamespace(f_flag=transport.os.ST_RDONLY))
    monkeypatch.setattr(signal, 'alarm', lambda value: None)
    monkeypatch.setattr(
        sys, 'argv', ['role', role, p.project, str(p.connection_id), reservation.task_id, reservation.nonce]
    )
    calls = []

    def reviewer(*args, **kw):
        assert args[4] == keys['reviewer'] and kw['binding_current']()
        calls.append('reviewer')

    def custody(*args, **kw):
        assert kw['binding_current']()
        calls.append('measurement-custody')

    monkeypatch.setattr(transport, 'serve_prewarmed_combined_reviewer', reviewer)
    monkeypatch.setattr(transport, 'serve_prewarmed_combined_custody', custody)
    transport.main()
    assert calls == [role]


@pytest.mark.parametrize('role', ['measurement-custody', 'reviewer'])
def test_prepared_native_unused_role_can_retire_without_signing(opened, monkeypatch, role):
    from dataclasses import asdict
    from io import BytesIO

    candidate, context, _, _, _ = opened
    _, p, pins, roots, _, _, _, keys = candidate
    reservation = context.mounted.reservation
    reader = BytesIO(transport.canonical_statement({'finish': asdict(reservation)}) + b'\n')
    writer = BytesIO()
    monkeypatch.setattr(
        key_service,
        'acquire_worker_custody_token',
        lambda **kw: pytest.fail('unused role must never access native custody'),
    )
    if role == 'reviewer':
        transport.serve_prewarmed_combined_reviewer(
            p,
            pins,
            roots,
            reservation,
            keys['reviewer'],
            reader,
            writer,
            binding_current=lambda: True,
            hold_terminal=True,
        )
    else:
        transport.serve_prewarmed_combined_custody(
            p, pins, roots, reservation, reader, writer, binding_current=lambda: True, hold_terminal=True
        )
    assert writer.getvalue().splitlines() == [
        transport.prewarmed_ready(reservation, role),
        transport.role_finished(reservation, role),
    ]
