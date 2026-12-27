"""Exact protected result-key delivery and one-use worker proof contracts."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.infrastructure_automation.remote_result_handoff import RemoteResultBinding
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence
from tests.integrations.test_remote_result_handoff_5555 import _TARGETS, _payload
from tests.unit.test_worker_authority_principals_6460 import fixture


@pytest.fixture
def context():
    from app.bootstrap.result_key_operator import ResultKeyContext
    from scripts.devcontainer.worker_authority_principals import appointment_fingerprint

    p, keys = fixture()
    keys['runtime'] = Ed25519PrivateKey.generate()
    p = replace(p, runtime_root=keys['runtime'].public_key().public_bytes_raw())
    now = datetime.now(UTC)
    expiry = now + timedelta(seconds=45)
    binding = RemoteResultBinding(str(uuid4()), '1' * 64, '2' * 64, '3' * 64, '4' * 64, '5' * 64, '6' * 64)
    scope = {
        'job_public_id': binding.job_public_id,
        'task_id': str(uuid4()),
        'request_fingerprint': '7' * 64,
        'worker_identity': 'automation@fixture',
        'runtime_identity': '8' * 64,
        'launch_nonce': '9' * 64,
    }
    value = ResultKeyContext(
        appointment_fingerprint(p),
        p.project,
        p.connection_id,
        scope,
        binding,
        'a' * 64,
        RuntimeMeasurementEvidence(binding.runtime_evidence_fingerprint, now - timedelta(seconds=1), expiry),
        _TARGETS,
        expiry,
        None,
        None,
    )
    return p, keys, value, now


@pytest.mark.parametrize('drift', ['none', 'wrong_key', 'wrong_task', 'wrong_checkpoint', 'wrong_launch', 'expired'])
def test_worker_offer_and_receipt_are_exact(context, drift):
    from scripts.devcontainer import worker_result_key_delivery as delivery
    from scripts.devcontainer.worker_result_session import ResultWorkerSession

    p, keys, value, now = context
    worker = ResultWorkerSession(value)
    offer = worker.offer()
    if drift == 'wrong_key':
        offer = replace(offer, public_key=Ed25519PrivateKey.generate().public_key().public_bytes_raw())
    elif drift == 'wrong_task':
        value = replace(value, scope={**value.scope, 'task_id': str(uuid4())})
    elif drift == 'wrong_checkpoint':
        value = replace(value, checkpoint_fingerprint='b' * 64)
    elif drift == 'wrong_launch':
        value = replace(value, scope={**value.scope, 'launch_nonce': 'b' * 64})
    elif drift == 'expired':
        now = value.expires_at
    candidate = delivery.result_key_candidate(p, value, offer, issued_at=now, now=now)
    assert (candidate is not None) == (drift == 'none')


def test_result_key_delivery_and_start_proof(context, monkeypatch):
    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation import remote_result_key
    from scripts.devcontainer import worker_result_key_delivery as delivery
    from scripts.devcontainer.worker_result_session import ResultWorkerSession

    p, keys, value, now = context
    session = ResultWorkerSession(value)
    candidate = delivery.result_key_candidate(p, value, session.offer(), issued_at=now, now=now)
    assert candidate is not None
    root = keys['runtime']
    signature = root.sign(candidate.statement)
    wire = delivery.signed_result_key(candidate, signature, p.runtime_root, now=now)
    receipt_files = {'runtime-root.pub': p.runtime_root.hex().encode(), candidate.name: wire}
    monkeypatch.setattr(remote_result_key, 'read_authority_file', lambda _d, n: receipt_files.get(n))
    receipt = remote_result_key._read_receipt(value.binding, value.measurement, now=now)
    assert receipt.result_key == session.offer().public_key
    proof = session.start_proof(now=now)
    assert proof is not None
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    Ed25519PublicKey.from_public_bytes(receipt.result_key).verify(
        proof,
        canonical_statement(
            {
                'schema': 'kaori.automation.remote_facts_start.v1',
                'binding': asdict(value.binding),
                'task_id': value.scope['task_id'],
                'result_key_receipt_fingerprint': receipt.fingerprint,
            }
        ),
    )
    assert session.start_proof(now=now) is None
    started = replace(value, started_at=now, start_fingerprint='b' * 64)
    assert not session.accept_start(p, started, None, now=now)
    ack = delivery.authorize_worker_start(p, keys['reviewer'], started, nonce=value.scope['launch_nonce'], now=now)
    assert ack is not None and session.accept_start(p, started, ack, now=now)
    from app.infrastructure_automation.remote_result_handoff import _facts

    facts = _facts(_payload()['facts'], _TARGETS)
    result = session.finish(facts, now=now)
    assert result is not None
    assert session.finish(facts, now=now) is None
    verified = remote_result_key.verify_independently_bound_result(
        result,
        binding=value.binding,
        measurement=value.measurement,
        targets=value.targets,
        not_before=now,
        not_after=value.expires_at,
        now=now,
    )
    assert verified.facts.committed_summary()['full_preflight_verified'] is False


@pytest.mark.parametrize('drift', ['none', 'scope', 'appointment', 'nonce', 'expired', 'different_launch'])
def test_context_read_and_authorization_binds_exact_worker(context, drift):
    from app.bootstrap.result_key_operator import context_wire, decode_result_context, result_read_ref
    from scripts.devcontainer import worker_result_key_delivery as delivery
    from scripts.devcontainer.worker_result_session import ResultWorkerSession

    p, keys, value, now = context
    original = value
    if drift == 'scope':
        value = replace(value, scope={**value.scope, 'task_id': str(uuid4())})
    elif drift == 'appointment':
        value = replace(value, appointment='0' * 64)
    elif drift == 'expired':
        now = value.expires_at
    decoded = decode_result_context(context_wire(value), p, original.scope, now=now)
    if drift in ('scope', 'appointment', 'expired'):
        assert decoded is None
        return
    assert decoded == value and len(result_read_ref(p, value.scope)) == 64
    worker = ResultWorkerSession(value)
    offer = worker.offer()
    candidate = delivery.result_key_candidate(p, value, offer, issued_at=now, now=now)
    assert candidate is not None
    auth = delivery.authorize_result_key(
        p,
        keys['reviewer'],
        value,
        offer,
        candidate,
        observed_launch_nonce='0' * 64 if drift == 'different_launch' else value.scope['launch_nonce'],
        signing_nonce='b' * 64,
        delivery_nonce='c' * 64,
        now=now,
    )
    if drift == 'different_launch':
        assert auth is None
        return
    assert auth is not None
    assert delivery.verify_result_authorization(
        p,
        value,
        offer,
        candidate,
        auth,
        signing_nonce='0' * 64 if drift == 'nonce' else 'b' * 64,
        delivery_nonce='c' * 64,
        now=now,
    ) == (drift == 'none')


@pytest.mark.parametrize('failure', ['none', 'stale', 'conflict'])
def test_root_writer_create_only_and_rollback(context, monkeypatch, tmp_path, failure):
    import os

    from scripts.devcontainer import worker_result_key_delivery as delivery
    from scripts.devcontainer.worker_result_session import ResultWorkerSession

    p, keys, value, now = context
    worker = ResultWorkerSession(value)
    offer = worker.offer()
    candidate = delivery.result_key_candidate(p, value, offer, issued_at=now, now=now)
    auth = delivery.authorize_result_key(
        p,
        keys['reviewer'],
        value,
        offer,
        candidate,
        observed_launch_nonce=value.scope['launch_nonce'],
        signing_nonce='b' * 64,
        delivery_nonce='c' * 64,
        now=now,
    )
    signature = keys['runtime'].sign(candidate.statement)
    path = tmp_path / candidate.name
    monkeypatch.setattr(delivery, '_open_writer', lambda _: os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY))
    monkeypatch.setattr(delivery, '_writer_mount', lambda _: True)
    monkeypatch.setattr(delivery, '_DESTINATION', str(tmp_path))
    monkeypatch.setattr(delivery, '_pin_readback', lambda *_: None)
    monkeypatch.setattr(delivery, '_read_public_install_file', lambda _, name, limit: (tmp_path / name).read_bytes())
    if failure == 'conflict':
        path.write_bytes(b'prior immutable data')
    count = 0

    def current():
        nonlocal count
        count += 1
        return None if failure == 'stale' and count >= 3 else value

    kwargs = dict(signing_nonce='b' * 64, delivery_nonce='c' * 64, current=current, clock=lambda: now)
    if failure == 'none':
        assert delivery.install_result_key(p, value, offer, candidate, auth, signature, **kwargs)
        before = path.read_bytes()
        assert delivery.install_result_key(p, value, offer, candidate, auth, signature, **kwargs)
        assert before == path.read_bytes()
    else:
        with pytest.raises(ValueError):
            delivery.install_result_key(p, value, offer, candidate, auth, signature, **kwargs)
        assert (not path.exists()) if failure == 'stale' else path.read_bytes() == b'prior immutable data'
    assert not list(tmp_path.glob('.result-key-*'))


def test_result_transport_jobs_separate_reviewer_private_key_from_db(context):
    from scripts.devcontainer.worker_authority_ledger_launcher import ledger_job

    p, _, value, _ = context
    common = dict(
        project=p.project,
        cluster=p.cluster,
        source=p.source_revision,
        native_source=p.source_revision,
        image='sha256:' + 'a' * 64,
        checkout='/workspace/kaori',
        connection_id=p.connection_id,
        nonce='b' * 64,
    )
    proof = ledger_job(**common, operation='result-prove', db_version=None, review_scope=None)
    assert proof[proof.index('--network') + 1] == 'none'
    assert any('/reviewer/identity.pem' in arg for arg in proof)
    assert not any('postgresql-runtime.json' in arg or 'remote-review-source' in arg for arg in proof)
    config = {
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
    }
    read = ledger_job(**common, operation='result-read', db_version=1, review_scope=config)
    assert any('remote-review-source' in arg and 'readonly' in arg for arg in read)
    assert any('automation-worker-authority' in arg and 'readonly' in arg for arg in read)
    assert any('postgresql-runtime.json' in arg and 'readonly' in arg for arg in read)
    assert not any('/reviewer/identity.pem' in arg for arg in read)


def test_ninety_second_consumed_attempt_keeps_individual_role_proofs_short(context, monkeypatch):
    from app.bootstrap.result_key_operator import valid_result_context
    from app.infrastructure_automation.remote_attempt_authority import ConsumedAttemptAuthority
    from scripts.devcontainer import (
        worker_result_key_delivery as delivery,
    )
    from scripts.devcontainer import (
        worker_result_key_transport as transport,
    )
    from scripts.devcontainer import (
        worker_result_runtime as runtime,
    )
    from scripts.devcontainer.worker_result_session import ResultWorkerSession

    p, keys, value, now = context
    authority = ConsumedAttemptAuthority(
        'b' * 64,
        value.measurement.fingerprint,
        'c' * 64,
        'd' * 64,
        now,
        value.measurement.expires_at,
        now + timedelta(seconds=90),
    )
    value = replace(value, expires_at=authority.expires_at, attempt_authority=authority)
    assert valid_result_context(p, value, now=now)
    assert not valid_result_context(p, replace(value, attempt_authority=None), now=now)
    session = ResultWorkerSession(value)
    offer = session.offer()
    candidate = delivery.result_key_candidate(p, value, offer, issued_at=now, now=now)
    assert candidate is not None
    auth = delivery.authorize_result_key(
        p,
        keys['reviewer'],
        value,
        offer,
        candidate,
        observed_launch_nonce=value.scope['launch_nonce'],
        signing_nonce='a' * 64,
        delivery_nonce='b' * 64,
        now=now,
    )
    assert auth is not None
    import json

    assert datetime.fromisoformat(json.loads(auth.signing.statement)['expires_at']) == now + timedelta(seconds=60)
    assert candidate.expires_at == now + timedelta(seconds=90)
    assert 60 < transport._remaining(value) <= 90
    calls = []
    monkeypatch.setattr(runtime, '_run_isolated_watchdog', lambda run, **kw: calls.append(kw))
    runtime.run_result_worker_namespace(p, value, reader=None, writer=None, collect=lambda _: None, clock=lambda: now)
    assert calls == [{'timeout_seconds': 90, '_attempt_authority': authority}]
