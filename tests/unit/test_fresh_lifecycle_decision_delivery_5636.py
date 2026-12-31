from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import fresh_lifecycle_decision as decision
from scripts.devcontainer import fresh_native_custody_public as public


@pytest.fixture
def stage(tmp_path):
    now = datetime.now(UTC)
    binding = public.Binding(
        'kaori-dev-fresh-vscode-' + 'a' * 16,
        '12345678-1234-4234-8234-123456789abc',
        'b' * 40,
        'sha256:' + 'c' * 64,
    )
    args = dict(binding=binding, session_nonce='d'*32, request_nonce='e'*32, stage='virgin-schema')
    request = decision.read_request(decision.request_wire(issued=now, **args), now=now, **args)
    key = Ed25519PrivateKey.generate()
    pin = key.public_key().public_bytes_raw()
    exchange = tmp_path / 'exchange'
    state = tmp_path / 'protected-state'
    for path in (exchange, state):
        path.mkdir(mode=0o700)
    payload = decision.approval_payload(request, now)
    wire = public.canonical({'payload': payload, 'signature': key.sign(public.canonical(payload)).hex()})
    return request, now, pin, exchange, state, wire


def test_delivery_and_consumption_are_exact_create_only(stage):
    from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery

    request, now, pin, exchange, state, wire = stage
    delivery.issue_request(exchange, request, now=now)
    with pytest.raises(ValueError):
        delivery.issue_request(exchange, request, now=now)
    with pytest.raises(ValueError):
        delivery.consume_approval(exchange,state,request,pin,now=now)
    assert not list(state.iterdir())
    delivery.publish_approval(exchange,request,pin,wire,now=now)
    with pytest.raises(ValueError):
        delivery.publish_approval(exchange,request,pin,wire,now=now)
    assert delivery.consume_approval(exchange,state,request,pin,now=now)==request.fingerprint
    assert len(list(state.iterdir())) == 1
    with pytest.raises(ValueError):
        delivery.consume_approval(exchange,state,request,pin,now=now)


def test_tamper_and_symlink_refuse_without_protected_claim(stage):
    from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery

    request, now, pin, exchange, state, wire = stage
    delivery.issue_request(exchange,request,now=now)
    with pytest.raises(ValueError):
        delivery.publish_approval(exchange,request,pin,wire+b' ',now=now)
    delivery.publish_approval(exchange,request,pin,wire,now=now)
    request_path=exchange/'virgin-schema.request.json'
    request_path.write_bytes(request.raw+b' ')
    with pytest.raises(ValueError):
        delivery.consume_approval(exchange,state,request,pin,now=now)
    assert not list(state.iterdir())
    request_path.write_bytes(request.raw)
    real=exchange/'virgin-schema.approval.json'
    moved=exchange/'other'
    real.rename(moved)
    real.symlink_to(moved)
    with pytest.raises(ValueError):
        delivery.consume_approval(exchange,state,request,pin,now=now)
    assert not list(state.iterdir())


def test_parallel_claim_only_one_consumer(stage):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery

    request, now, pin, exchange, state, wire = stage
    delivery.issue_request(exchange,request,now=now)
    delivery.publish_approval(exchange,request,pin,wire,now=now)
    barrier=Barrier(2)
    def consume():
        barrier.wait(timeout=3)
        try:
            return delivery.consume_approval(exchange,state,request,pin,now=now)
        except ValueError:
            return 'refused'
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=[pool.submit(consume) for _ in range(2)]
        assert sorted(r.result(timeout=10) for r in results)==sorted((request.fingerprint,'refused'))
    assert len(list(state.iterdir()))==1


def test_insecure_directory_cannot_publish(stage):
    from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery

    request, now, pin, exchange, state, wire = stage
    exchange.chmod(0o755)
    with pytest.raises(ValueError):
        delivery.issue_request(exchange,request,now=now)
    assert not list(exchange.iterdir())
    exchange.chmod(0o700)
    delivery.issue_request(exchange,request,now=now)
    delivery.publish_approval(exchange,request,pin,wire,now=now)
    state.chmod(0o755)
    with pytest.raises(ValueError):
        delivery.consume_approval(exchange,state,request,pin,now=now)
    assert not list(state.iterdir())


def test_stage_refusal_prevents_publication_and_consumption(stage):
    from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery

    request, now, pin, exchange, state, wire = stage
    delivery.issue_request(exchange,request,now=now)
    assert delivery.refuse_stage(exchange,request.stage) is True
    assert delivery.refuse_stage(exchange,request.stage) is True
    with pytest.raises(ValueError):
        delivery.publish_approval(exchange,request,pin,wire,now=now)
    with pytest.raises(ValueError):
        delivery.consume_approval(exchange,state,request,pin,now=now)
    assert not list(state.iterdir())


def test_late_refusal_does_not_revoke_delivered_approval(stage):
    from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery

    request, now, pin, exchange, state, wire = stage
    delivery.issue_request(exchange,request,now=now)
    delivery.publish_approval(exchange,request,pin,wire,now=now)
    assert delivery.refuse_stage(exchange,request.stage) is False
    assert delivery.consume_approval(exchange,state,request,pin,now=now)==request.fingerprint
