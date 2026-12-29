"""Protected v4 request read transport with real disposable PostgreSQL audit rows."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native

from app.bootstrap import combined_technical_request_operator as operator
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_combined_technical_request as requests
from scripts.devcontainer import worker_combined_technical_request_transport as transport
from scripts.devcontainer.worker_authority_ledger_launcher import ledger_job


def clock():
    return datetime.now(UTC)


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'wrong-nonce',
        'wrong-proof',
        'withdrawn',
        'request-drift',
        'target-drift',
        'owner-drift',
        'foreign-appointment',
    ],
)
def test_protected_request_read_exact_and_rollback(native, monkeypatch, fault):
    controller, keys, p, pins, roots, req, _, _, _ = native
    session, values, state, now = controller
    scope = {'request_fingerprint': req.decision.request.request_fingerprint}
    nonce = '9' * 64
    raw = transport.request_wire(scope)
    monkeypatch.setattr(operator, 'read_protected_appointment', lambda **kw: p)
    monkeypatch.setattr(operator, 'begin_security_review_transaction', lambda: session.begin())
    monkeypatch.setattr(operator, 'review_combined_technical_source_candidate', lambda path: req.source)
    proof = transport.prove_request_read(p, keys['reviewer'], nonce=nonce, raw=raw, now=clock())
    assert proof is not None
    if fault == 'wrong-nonce':
        nonce = '8' * 64
    if fault == 'wrong-proof':
        proof = replace(proof, signature=b'0' * 64)
    if fault == 'withdrawn':
        with session.begin():
            assert requests.stage_combined_withdrawal(
                source=req.source,
                actor_id=req.decision.request.actor_id,
                connection_id=p.connection_id,
                decision_actor_id=req.decision.checker_id,
                expected_request_fingerprint=req.decision.request.request_fingerprint,
                now=clock(),
            )
    if fault == 'request-drift':
        scope = {'request_fingerprint': '0' * 64}
        raw = transport.request_wire(scope)
        proof = transport.prove_request_read(p, keys['reviewer'], nonce=nonce, raw=raw, now=clock())
    if fault == 'target-drift':
        altered = replace(req.target, context=replace(req.target.context, host_access_fingerprint='0' * 64))
        monkeypatch.setattr(requests, 'read_combined_technical_context', lambda **kw: altered)
    if fault == 'owner-drift':
        calls = 0
        original = requests.read_combined_technical_context

        def changing(**kw):
            nonlocal calls
            calls += 1
            value = original(**kw)
            return replace(value, expires_at=value.expires_at - timedelta(seconds=1)) if calls > 1 else value

        monkeypatch.setattr(requests, 'read_combined_technical_context', changing)
    if fault == 'foreign-appointment':
        monkeypatch.setattr(
            operator, 'read_protected_appointment', lambda **kw: replace(p, connection_id=p.connection_id + 1)
        )
    packed = transport.read_request_packet(raw, proof)
    result = transport.execute_request_read(
        p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root), nonce=nonce, raw=packed
    )
    assert not session.in_transaction()
    if fault is None:
        actual = transport.decode_request_result(result, p, scope, nonce=nonce, now=clock())
        assert actual is not None
        assert (actual.source, actual.target, actual.decision) == (req.source, req.target, req.decision)
        assert transport.decode_request_result(result, p, scope, nonce='0' * 64, now=clock()) is None
        assert transport.decode_request_result(result, p, scope, nonce=nonce, now=req.decision.expires_at) is None
        assert transport.decode_request_result(result + b' ', p, scope, nonce=nonce, now=clock()) is None
        import json

        envelope = json.loads(result)
        projection = json.loads(bytes.fromhex(envelope['wire']))
        projection['target']['inventory_source_revision'] = 'b' * 40
        envelope['wire'] = canonical_statement(projection).hex()
        assert (
            transport.decode_request_result(canonical_statement(envelope), p, scope, nonce=nonce, now=clock()) is None
        )
    else:
        assert transport.decode_request_result(result, p, scope, nonce=nonce, now=clock()) is None


def test_protection_reviewer_accepts_only_fixed_scope_and_canonical_packet(native):
    _, keys, p, _, _, req, _, _, _ = native
    allowed = {'request_fingerprint': req.decision.request.request_fingerprint}
    for bad in (
        {},
        {**allowed, 'actor_id': req.decision.request.actor_id},
        {**allowed, 'operation': 'grant'},
        {'request_fingerprint': 'A' * 64},
    ):
        assert (
            transport.prove_request_read(
                p,
                keys['reviewer'],
                nonce='9' * 64,
                raw=canonical_statement({'schema': transport.REQUEST_SCHEMA, 'scope': bad}),
                now=clock(),
            )
            is None
        )
    valid = transport.request_wire(allowed)
    assert transport.prove_request_read(p, keys['observer'], nonce='9' * 64, raw=valid, now=clock()) is None
    assert transport.prove_request_read(p, keys['reviewer'], nonce='9' * 64, raw=valid + b' ', now=clock()) is None


def test_combined_read_job_separates_reviewer_from_database_and_source(native):
    _, _, p, pins, _, _, _, _, _ = native
    common = dict(
        project=p.project,
        cluster=p.cluster,
        source=p.source_revision,
        native_source=p.source_revision,
        image=pins.image,
        checkout='/workspace/kaori',
        connection_id=p.connection_id,
        nonce='9' * 64,
    )
    scope = {
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
    }
    signer = ledger_job(**common, operation='combined-request-prove', db_version=None, review_scope=None)
    reader = ledger_job(**common, operation='combined-request-read', db_version=1, review_scope=scope)
    assert 'none' in signer
    assert any('/run/kaori/principal-role/identity.pem' in x for x in signer)
    assert not any('setup-db' in x or 'remote-combined-technical-source' in x for x in signer)
    assert any('/run/kaori/setup-db/postgresql-runtime.json' in x for x in reader)
    assert any('remote-combined-technical-source' in x and 'readonly' in x for x in reader)
    assert not any('/run/kaori/principal-role/identity.pem' in x for x in reader)


@pytest.mark.parametrize('fault', [None, 'bad-proof', 'owner-unavailable', 'binding-drift', 'wrong-native-source'])
def test_parent_request_exchange_is_exact_and_never_retries(native, monkeypatch, fault):
    import secrets

    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
    from scripts.devcontainer.worker_authority_principals import _encode
    from scripts.devcontainer.worker_ledger_transport import encode_read_proof

    controller, keys, p, pins, _, req, _, _, _ = native
    session, _, _, _ = controller
    nonce = '9' * 64
    monkeypatch.setattr(secrets, 'token_hex', lambda size: nonce)
    monkeypatch.setattr(operator, 'read_protected_appointment', lambda **kw: p)
    monkeypatch.setattr(operator, 'begin_security_review_transaction', lambda: session.begin())
    monkeypatch.setattr(operator, 'review_combined_technical_source_candidate', lambda path: req.source)
    calls = []
    checks = []

    def current():
        checks.append(True)
        if fault == 'binding-drift' and len(checks) > 1:
            raise ValueError()

    bound = BoundLedger(
        p.project,
        p.cluster,
        p.source_revision,
        'b' * 40 if fault == 'wrong-native-source' else p.source_revision,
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

    def exchange(op, body, timeout, actual_nonce):
        assert actual_nonce == nonce
        calls.append(op)
        if op == 'combined-request-prove':
            proof = transport.prove_request_read(p, keys['reviewer'], nonce=nonce, raw=body, now=clock())
            assert proof is not None and timeout == 20
            return encode_read_proof(replace(proof, signature=b'0' * 64) if fault == 'bad-proof' else proof)
        assert op == 'combined-request-read' and timeout == 40
        if fault == 'owner-unavailable':
            return None
        return transport.execute_request_read(
            p, ('1' * 64, '2' * 64, p.review_root, p.runtime_root), nonce=nonce, raw=body
        )

    actual = transport.collect_current_combined_request(
        bound, {'request_fingerprint': req.decision.request.request_fingerprint}, clock=clock, exchange=exchange
    )
    if fault is None:
        assert actual is not None and actual.decision == req.decision
        assert len(checks) == 3
    else:
        assert actual is None
    assert calls == (
        []
        if fault == 'wrong-native-source'
        else ['combined-request-prove']
        if fault in ('bad-proof', 'binding-drift')
        else ['combined-request-prove', 'combined-request-read']
    )
    assert not session.in_transaction()


@pytest.mark.parametrize('controller', ['dns'], indirect=True)
def test_protected_provider_dns_policy_survives_exact_request_read(native, monkeypatch):
    _controller, _keys, _p, _pins, _roots, req, *_ = native
    assert req.target.context.dns_policy_ref is not None
    assert len(req.target.context.dns_requirements) == 3
    test_protected_request_read_exact_and_rollback(native, monkeypatch, None)
