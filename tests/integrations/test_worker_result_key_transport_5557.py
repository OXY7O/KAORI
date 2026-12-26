"""Result key and material role transport exact-wire regressions."""

from dataclasses import replace
from typing import Any

from scripts.devcontainer import worker_result_key_transport as svc
from scripts.devcontainer.worker_result_session import ResultWorkerSession
from tests.integrations.test_result_worker_delivery_5557 import context  # noqa: F401
from tests.integrations.test_ssh_material_broker_5204 import material_plan  # noqa: F401


def test_result_key_approval_and_fresh_context_proofs_bind_offer_and_nonce(context):  # noqa: F811
    p, keys, value, now = context
    offer = ResultWorkerSession(value).offer()
    req = svc.DeliveryRequest(value, offer, 'b' * 64, 'c' * 64)
    wire = svc.delivery_request_wire(req)
    decoded = svc.decode_delivery_request(wire, p, now=now)
    assert decoded == req
    approved = svc.authorize_delivery(p, keys['reviewer'], wire, now=now)
    assert approved is not None
    pair = svc.decode_authorized_delivery(approved, p, now=now)
    assert pair is not None and pair.request == req
    assert svc.decode_authorized_delivery(approved + b' ', p, now=now) is None
    assert svc.decode_authorized_delivery(approved, p, now=value.expires_at) is None
    assert svc.authorize_delivery(p, keys['observer'], wire, now=now) is None
    assert (
        svc.authorize_delivery(
            p, keys['reviewer'], svc.delivery_request_wire(replace(req, signing_nonce=req.delivery_nonce)), now=now
        )
        is None
    )
    proof = svc.confirm_current_context(p, keys['reviewer'], value, nonce='d' * 64, now=now)
    assert proof is not None
    fresh = svc.current_response(value, proof)
    assert svc.verify_current_response(fresh, p, value, nonce='d' * 64, now=now) == value
    assert svc.verify_current_response(fresh, p, value, nonce='e' * 64, now=now) is None
    assert svc.verify_current_response(fresh, p, value, nonce='d' * 64, now=value.expires_at) is None


def test_committed_material_proof_uses_exact_private_receipt(material_plan):  # noqa: F811
    from dataclasses import asdict

    from app.bootstrap.remote_ssh_material_operator import _encoded
    from app.common.credential_version_proof import canonical_statement

    p, keys, ctx, plan, receipt, now = material_plan
    wire = canonical_statement(
        {
            'schema': 'kaori.automation.committed_material_use.v1',
            'plan': _encoded(plan).hex(),
            'receipt': {**asdict(receipt), 'expires_at': receipt.expires_at.isoformat()},
        }
    )
    proof = svc.authorize_committed_material(p, keys['reviewer'], ctx, wire, nonce='d' * 64, now=now)
    assert proof is not None
    assert svc.authorize_committed_material(p, keys['reviewer'], ctx, wire, nonce='d' * 64, now=ctx.expires_at) is None
    assert svc.authorize_committed_material(p, keys['reviewer'], ctx, wire + b' ', nonce='d' * 64, now=now) is None
    assert svc.authorize_committed_material(p, keys['observer'], ctx, wire, nonce='d' * 64, now=now) is None


def test_result_key_roles_separate_native_custody_from_reviewer_and_writer(context):  # noqa: F811
    p, _, _, _ = context
    common: dict[str, Any] = dict(
        project=p.project,
        cluster=p.cluster,
        source=p.source_revision,
        image='sha256:' + 'a' * 64,
        checkout='/workspace/kaori',
        connection_id=p.connection_id,
    )
    reviewer = svc.result_key_job(**common, role='reviewer-key')
    native = svc.result_key_job(**common, role='custody')
    writer = svc.result_key_job(**common, role='writer')
    material = svc.result_key_job(**common, role='reviewer-material')
    assert reviewer[reviewer.index('--network') + 1] == 'none'
    assert any('reviewer/identity.pem' in x for x in reviewer)
    assert native[native.index('--network') + 1] == p.project + '_default'
    assert any('identities/measurement.pem' in x for x in native)
    assert not any('reviewer/identity.pem' in x or 'postgresql-runtime' in x for x in native)
    assert writer[writer.index('--network') + 1] == 'none'
    assert writer[writer.index('--user') + 1] == '0:0'
    assert not any(
        'identity.pem' in x or 'identities/measurement.pem' in x or 'postgresql-runtime' in x for x in writer
    )
    assert any('issuer-authority' in x and 'readonly' in x for x in material)


def test_guarded_parent_pipe_enforces_unique_currentness_challenges(context, monkeypatch):  # noqa: F811
    import subprocess
    import sys

    import pytest

    _, _, value, _ = context
    real = subprocess.Popen
    nonce = 'a' * 64
    script = (
        'import sys,json;sys.stdin.buffer.readline();'
        "print(json.dumps({'kind':'verify-current','challenge':'"
        + nonce
        + "'},sort_keys=True,separators=(',',':')),flush=True);"
        'sys.stdin.buffer.readline();'
        "print(json.dumps({'kind':'result-key-installed'},sort_keys=True,separators=(',',':')),flush=True)"
    )
    calls = []

    def fake_process(_args, **kwargs):
        return real([sys.executable, '-B', '-c', script], **kwargs)

    monkeypatch.setattr(svc.subprocess, 'Popen', fake_process)
    answer = svc._guarded_call(
        [], b'{}', value, lambda challenge: calls.append(challenge) or b'{}', terminal='result-key-installed'
    )
    assert answer == {'kind': 'result-key-installed'} and calls == [nonce]
    script = (
        'import sys,json;sys.stdin.buffer.readline();'
        "print(json.dumps({'kind':'verify-current','challenge':'"
        + nonce
        + "'},sort_keys=True,separators=(',',':')),flush=True);"
        'sys.stdin.buffer.readline();'
        "print(json.dumps({'kind':'verify-current','challenge':'"
        + nonce
        + "'},sort_keys=True,separators=(',',':')),flush=True);"
        'sys.stdin.buffer.readline()'
    )
    calls.clear()
    with pytest.raises(ValueError):
        svc._guarded_call(
            [], b'{}', value, lambda challenge: calls.append(challenge) or b'{}', terminal='result-key-installed'
        )
    assert calls == [nonce]
