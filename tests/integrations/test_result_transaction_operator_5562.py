"""Protected transaction intent and replay boundary (#5562)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.bootstrap import result_transaction_operator as owner
from app.bootstrap.result_key_operator import context_wire
from scripts.devcontainer.worker_authority_principals import verify_role_proof
from tests.integrations.test_result_worker_delivery_5557 import context  # noqa: F401


def _request(value):
    return owner.OwnerRequest(
        'start',
        owner.LaunchIdentity(value.scope['task_id'], value.scope['launch_nonce'], 'a' * 64),
        value.scope,
        context_wire(value),
        b'p' * 64,
    )


def test_intent_binds_exact_context_payload_container_and_worker(context):  # noqa: F811
    p, keys, value, now = context
    request = _request(value)
    proof = owner.authorize_request(p, keys['reviewer'], request, nonce='b' * 64, now=now)
    assert proof is not None
    assert owner.decode_request(owner.request_wire(request), p, now=now) == request
    assert verify_role_proof(
        p,
        proof.statement,
        proof.signature,
        role='reviewer',
        operation='authorize-result-transaction',
        content_ref=owner.request_ref(p, request),
        nonce=proof.nonce,
        now=now,
    )
    for changed in (
        replace(request, payload=b'q' * 64),
        replace(request, launch=replace(request.launch, container_id='c' * 64)),
    ):
        assert not verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation='authorize-result-transaction',
            content_ref=owner.request_ref(p, changed),
            nonce=proof.nonce,
            now=now,
        )


@pytest.mark.parametrize('defect', ['unmatched_launch', 'wrong_task', 'wrong_operation', 'wrong_payload', 'expired'])
def test_request_rejects_wrong_phase_payload_or_deadline(context, defect):  # noqa: F811
    p, keys, value, now = context
    req = _request(value)
    if defect == 'unmatched_launch':
        req = replace(req, launch=replace(req.launch, launch_nonce='d' * 64))
    elif defect == 'wrong_task':
        req = replace(req, launch=replace(req.launch, task_id=str(uuid4())))
    elif defect == 'wrong_operation':
        req = replace(req, operation='material', payload=b'')
    elif defect == 'wrong_payload':
        req = replace(req, payload=b'bad')
    else:
        now = value.expires_at
    assert owner.decode_request(owner.request_wire(req), p, now=now) is None
    assert owner.authorize_request(p, keys['reviewer'], req, nonce='b' * 64, now=now) is None


def test_local_failure_requires_exact_attempt_identity_and_no_fabricated_remote_cessation(context):  # noqa: F811
    from app.bootstrap.result_failure_operator import ResultClosure

    p, _, value, _ = context
    launch = _request(value).launch
    closure = ResultClosure(launch.container_id, launch.launch_nonce, 'timeout', datetime.now(UTC), True)
    assert owner.failure_identity_matches(value, launch, closure)
    assert not owner.failure_identity_matches(value, launch, replace(closure, container_id='c' * 64))
    assert not owner.failure_identity_matches(value, launch, replace(closure, remote_cessation_verified=True))


def test_owner_transport_jobs_keep_reviewer_and_database_separate(context):  # noqa: F811
    from scripts.devcontainer.worker_authority_ledger_launcher import LedgerJobScope, ledger_job

    p, _, _, _ = context
    common = LedgerJobScope(
        project=p.project,
        cluster=p.cluster,
        source=p.source_revision,
        native_source=p.source_revision,
        image='sha256:' + 'a' * 64,
        checkout='/workspace/kaori',
        connection_id=p.connection_id,
        nonce='b' * 64,
    )
    config = {
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
    }
    for operation in ('owner-prove', 'owner-failure-prove'):
        proof = ledger_job(**common, operation=operation, db_version=None, review_scope=None)
        assert proof[proof.index('--network') + 1] == 'none'
        assert any('/reviewer/identity.pem' in arg for arg in proof)
        assert not any('postgresql-runtime.json' in arg or 'remote-review-source' in arg for arg in proof)
    for operation in ('owner-run', 'owner-failure-run'):
        writer = ledger_job(**common, operation=operation, db_version=1, review_scope=config)
        assert any('remote-review-source' in arg and 'readonly' in arg for arg in writer)
        assert any('automation-worker-authority' in arg and 'readonly' in arg for arg in writer)
        assert any('postgresql-runtime.json' in arg and 'readonly' in arg for arg in writer)
        assert not any('/reviewer/identity.pem' in arg or '/observer/identity.pem' in arg for arg in writer)


def test_wire_role_proof_exact_nonce_and_failure_historical_decode(context):  # noqa: F811
    from app.bootstrap.result_failure_operator import ResultClosure, closure_ref
    from scripts.devcontainer import worker_result_transaction_transport as transport
    from scripts.devcontainer.worker_authority_principals import RoleProof, role_statement

    p, keys, value, now = context
    request = _request(value)
    raw = owner.request_wire(request)
    proof = transport.sign_request(p, keys['reviewer'], 'owner-prove', 'b' * 64, raw, now=now)
    assert proof is not None
    packet = transport.owner_packet(raw, proof)
    assert transport.decode_packet(packet, expected_nonce=proof.nonce) == (raw, proof, None)
    assert transport.decode_packet(packet, expected_nonce='c' * 64) is None
    assert transport.decode_packet(packet + b' ', expected_nonce=proof.nonce) is None

    closure = ResultClosure(request.launch.container_id, request.launch.launch_nonce, 'timeout', value.expires_at, True)
    raw = owner.failure_wire(value, request.launch, closure)
    observed = closure.observed_at
    assert owner.decode_failure_wire(raw, p, now=observed) == (value, request.launch, closure)
    assert owner.decode_failure_wire(raw, p, now=observed + timedelta(seconds=61)) is None
    nonce = 'd' * 64
    statement = role_statement(
        p,
        role='observer',
        operation='observe-result-cessation',
        content_ref=closure_ref(value, closure),
        nonce=nonce,
        issued_at=observed,
        expires_at=observed + timedelta(seconds=30),
    )
    proof = RoleProof(statement, keys['observer'].sign(statement), nonce)
    packet = transport.failure_review_packet(raw, proof)
    assert transport.sign_request(p, keys['reviewer'], 'owner-failure-prove', 'e' * 64, packet, now=observed)
    assert transport.sign_request(p, keys['reviewer'], 'owner-failure-prove', 'e' * 64, raw, now=observed) is None
