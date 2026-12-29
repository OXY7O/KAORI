"""Fixed v4 native decision wire and one-shot per-purpose challenge tests."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native

from app.bootstrap.combined_technical_request_operator import CombinedRequestProjection, encode_projection
from app.infrastructure_automation.remote_combined_technical_lifecycle import CombinedLaunchReservation
from scripts.devcontainer import worker_combined_technical_decision_transport as transport
from scripts.devcontainer import worker_combined_technical_decisions as decisions
from scripts.devcontainer.worker_authority_principals import appointment_fingerprint
from scripts.devcontainer.worker_combined_technical_request_transport import _result


def clock():
    return datetime.now(UTC)


@pytest.fixture
def context(native):
    _, keys, p, pins, roots, req, obs, current, _ = native
    reservation = CombinedLaunchReservation(str(uuid4()), uuid4().hex * 2)
    scope = {'request_fingerprint': req.decision.request.request_fingerprint}

    def owner():
        value = current()
        assert value is not None and value == (req.decision, req.target)
        nonce = uuid4().hex * 2
        projection = CombinedRequestProjection(
            appointment_fingerprint(p), p.project, nonce, req.source, value[1], value[0]
        )
        return nonce, _result(nonce, encode_projection(projection))

    nonce, raw = owner()
    value = transport.DecisionContext(reservation, nonce, raw, req, obs)
    return p, pins, roots, keys, value, scope, owner


def test_canonical_decision_context_rejects_cross_scope_and_proof_tamper(context):
    p, pins, roots, _, value, scope, _ = context
    wire = transport.context_wire(value)
    assert (
        transport.decode_context(wire, p, pins, roots, reservation=value.reservation, scope=scope, now=clock()) == value
    )
    assert (
        transport.decode_context(
            wire, p, pins, roots, reservation=replace(value.reservation, nonce='0' * 64), scope=scope, now=clock()
        )
        is None
    )
    assert (
        transport.decode_context(
            wire, p, pins, roots, reservation=value.reservation, scope={'request_fingerprint': '0' * 64}, now=clock()
        )
        is None
    )
    bad = replace(
        value,
        observation=replace(
            value.observation, observer_proof=replace(value.observation.observer_proof, signature=b'0' * 64)
        ),
    )
    assert (
        transport.decode_context(
            transport.context_wire(bad), p, pins, roots, reservation=value.reservation, scope=scope, now=clock()
        )
        is None
    )


def test_current_proof_binds_actual_owner_scope_context_purpose_and_nonce(context):
    p, pins, roots, keys, value, scope, owner = context
    owner_nonce, owner_reply = owner()
    nonce = uuid4().hex * 2
    raw = transport.confirm_current(
        p,
        pins,
        roots,
        value,
        keys['reviewer'],
        purpose='measurement',
        nonce=nonce,
        owner_nonce=owner_nonce,
        owner_reply=owner_reply,
        now=clock(),
    )
    assert raw is not None
    assert transport.verify_current(raw, p, pins, roots, value, purpose='measurement', nonce=nonce, now=clock()) == (
        value.request.decision,
        value.request.target,
    )
    assert transport.verify_current(raw, p, pins, roots, value, purpose='admission', nonce=nonce, now=clock()) is None
    assert (
        transport.verify_current(raw, p, pins, roots, value, purpose='measurement', nonce='0' * 64, now=clock()) is None
    )
    other = replace(value, reservation=replace(value.reservation, nonce='1' * 64))
    assert transport.verify_current(raw, p, pins, roots, other, purpose='measurement', nonce=nonce, now=clock()) is None
    assert (
        transport.confirm_current(
            p,
            pins,
            roots,
            value,
            keys['reviewer'],
            purpose='measurement',
            nonce=nonce,
            owner_nonce='0' * 64,
            owner_reply=owner_reply,
            now=clock(),
        )
        is None
    )


@pytest.mark.parametrize('fault', [None, 'reused-owner', 'wrong-purpose', 'wrong-signature'])
@pytest.mark.parametrize('capture_archive', [False, True])
def test_prepared_decision_roles_sign_exact_distinct_purpose_once(context, monkeypatch, fault, capture_archive):
    import base64
    import socket
    import threading

    from app.infrastructure_automation.remote_combined_technical_admission import verify_combined_attempt_admission

    p, pins, roots, keys, value, scope, owner = context
    accesses = []

    class Transit:
        def __init__(self, purpose):
            self.purpose = purpose

        def _request(self, path, *, token, method='GET', payload=None):
            _, _, mount, k = decisions.worker_custody_contract(p.project, self.purpose)
            assert token == 'fixture-only'
            if method == 'GET':
                assert path == f'/v1/{mount}/keys/{k}'
                return 200, {'data': keys[self.purpose].public_key().public_bytes_raw()}
            assert method == 'POST' and path == f'/v1/{mount}/sign/{k}' and payload['key_version'] == 1
            accesses.append(('sign', self.purpose))
            signature = keys[self.purpose].sign(base64.b64decode(payload['input']))
            if fault == 'wrong-signature' and self.purpose == 'admission':
                signature = b'0' * 64
            return 200, {'data': {'signature': 'vault:v1:' + base64.b64encode(signature).decode()}}

    def acquire(**kw):
        assert kw['project'] == p.project and kw['cluster_id'] == p.cluster
        purpose = kw['purpose']
        assert purpose in ('admission', 'transition')
        accesses.append(('token', purpose))
        return Transit(purpose), 'fixture-only'

    monkeypatch.setattr(decisions, 'acquire_worker_custody_token', acquire)
    monkeypatch.setattr(decisions, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(decisions, 'qualify_transit_public_key', lambda v, b: v)

    sockets = []
    streams = []
    threads = []
    failures = []

    def launch(role, target):
        left, right = socket.socketpair()
        sockets.extend((left, right))
        for sock in (left, right):
            sock.settimeout(6)
        hr, hw = left.makefile('rb'), left.makefile('wb')
        rr, rw = right.makefile('rb'), right.makefile('wb')
        streams.extend((hr, hw, rr, rw))

        def run():
            try:
                target(rr, rw)
            except Exception as exc:
                failures.append((role, type(exc).__name__))

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        threads.append(thread)
        assert transport._line(hr) == transport.ready(value.reservation, scope, role)
        return hr, hw

    read_count = 0
    last = None

    def read_owner():
        nonlocal read_count, last
        read_count += 1
        if fault == 'reused-owner' and read_count == 2:
            return last
        last = owner()
        return last

    try:
        rr, rw = launch(
            'reviewer',
            lambda r, w: transport.serve_reviewer(
                p, pins, roots, value.reservation, scope, keys['reviewer'], r, w, binding_current=lambda: True
            ),
        )
        mr, mw = launch(
            'measurement',
            lambda r, w: transport.serve_measurement(
                p, pins, roots, value.reservation, scope, keys['observer'], r, w, binding_current=lambda: True
            ),
        )
        signers = {}
        for role in ('admission', 'transition'):
            signers[role] = launch(
                role,
                lambda r, w, role=role: transport.serve_signer(
                    p, pins, roots, value.reservation, scope, role, r, w, binding_current=lambda: True
                ),
            )

        def reviewer_exchange(raw):
            transport._send(rw, raw)
            result = transport._line(rr)
            if (
                fault == 'wrong-purpose'
                and b'"purpose":"admission"' in result
                and b'combined_native_decision_approved' in result
            ):
                result = result.replace(b'"purpose":"admission"', b'"purpose":"transition"')
            return result

        result = transport.run_prepared_native_decisions(
            p,
            pins,
            roots,
            value,
            reviewer_exchange=reviewer_exchange,
            measurement_reader=mr,
            measurement_writer=mw,
            signers=signers,
            read_owner=read_owner,
            binding_current=lambda: True,
            clock=clock,
            capture_source_archive=capture_archive,
        )
        if fault is None:
            assert result is not None
            if capture_archive:
                import json

                intent, authority, wire = result
                row = json.loads(wire)
                assert row['selector'] == decisions.combined_observation_selector(value.request)
                assert row['source_ee_admission_verified'] is False
                assert not any(
                    marker in wire for marker in (b'HostConfig', b'VolumeOptions', b'consumers', b'owner_reply')
                )
            else:
                intent, authority = result
            assert verify_combined_attempt_admission(
                binding=intent.binding,
                targets=value.request.target.targets,
                evidence=authority.evidence,
                consumed_at=clock(),
            )
            assert accesses == [
                ('token', 'admission'),
                ('sign', 'admission'),
                ('token', 'transition'),
                ('sign', 'transition'),
            ]
            assert read_count == 12
            assert not failures
        else:
            assert result is None
            if fault in ('wrong-purpose', 'reused-owner'):
                assert not accesses
            else:
                assert accesses == [('token', 'admission'), ('sign', 'admission')]
    finally:
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        for thread in threads:
            thread.join(timeout=2)
            assert not thread.is_alive()
        for stream in streams:
            try:
                stream.close()
            except BrokenPipeError:
                if fault is None:
                    raise
        for sock in sockets:
            sock.close()


def test_reviewer_session_refuses_wrong_order_and_never_reopens(context):
    p, pins, roots, keys, value, scope, owner = context
    session = transport.DecisionReviewerSession(
        p, pins, roots, value.reservation, scope, value, keys['reviewer'], binding_current=lambda: True, clock=clock
    )
    nonce, raw = owner()
    wrong = transport.reviewer_frame('current', 'transition', nonce, raw, nonce=uuid4().hex * 2)
    with pytest.raises(ValueError):
        session.accept(wrong)
    nonce, raw = owner()
    with pytest.raises(ValueError):
        session.accept(transport.reviewer_frame('current', 'measurement', nonce, raw, nonce=uuid4().hex * 2))
