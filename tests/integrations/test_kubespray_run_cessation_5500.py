"""Synthetic signed cessation claims; no actual worker or target mutation."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace as Obj
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.infrastructure_automation.kubernetes import run_cessation as service
from app.integrations.secrets_management.secrets_pki.providers.credential_version_proof import canonical_statement


@pytest.fixture
def store(monkeypatch):
    now = datetime.now(UTC)
    reservation = str(uuid4())
    plan = Obj(
        public_id=str(uuid4()),
        result_summary_json={
            'source_sha': 'a' * 40,
            'execution_environment_digest': 'sha256:' + 'b' * 64,
        },
    )
    run = Obj(
        public_id=str(uuid4()),
        requested_by_user_id=7,
        status='running',
        attempt_count=1,
        started_at=now - timedelta(minutes=2),
        heartbeat_at=now - timedelta(seconds=20),
        celery_task_id='fixture-task',
        parameter_fingerprint='c' * 64,
    )
    fingerprint = 'd' * 64
    selector = service._selector(plan, run, fingerprint, reservation_id=reservation, actor_id=9)
    assert selector is not None
    payload = {
        'schema': service._SCHEMA,
        'state': 'cessation_claimed',
        'selector': selector,
        'issuer_id': 11,
        'runtime_instance_ref': '1' * 64,
        'dispatch_provenance_ref': '2' * 64,
        'cessation_evidence_ref': '3' * 64,
        'ceased_at': (now - timedelta(seconds=10)).isoformat(),
        'observed_at': (now - timedelta(seconds=5)).isoformat(),
        'issued_at': (now - timedelta(seconds=2)).isoformat(),
        'expires_at': (now + timedelta(minutes=1)).isoformat(),
    }
    key = Ed25519PrivateKey.generate()
    name = 'cessation-' + sha256(canonical_statement(selector)).hexdigest() + '.json'

    def sign(fields, signer=key):
        return canonical_statement(
            {
                'payload': fields,
                'signature': signer.sign(canonical_statement(fields)).hex(),
            }
        )

    files = {'cessation-root.pub': key.public_key().public_bytes_raw().hex().encode('ascii'), name: sign(payload)}
    monkeypatch.setattr(service, '_read_claim_file', files.get)
    monkeypatch.setattr(service, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(service, 'lock_explicit_permissions', lambda *args: True)
    monkeypatch.setattr(service, '_lock_adopted_run', lambda *args: (plan, run, fingerprint))
    return Obj(now=now, reservation=reservation, plan=plan, run=run, payload=payload, name=name, files=files, sign=sign)


def _review(store, actor=9):
    return service.review_run_cessation_claim(reservation_id=store.reservation, actor_id=actor)


def test_signed_claim_is_not_worker_cessation_or_release_authority(store):
    result = _review(store)
    assert result is not None
    assert result.fingerprint == sha256(store.files[store.name]).hexdigest()
    assert result.expires_at == store.now + timedelta(seconds=55)
    assert result.worker_stopped_verified is False
    assert result.provisioning_verified is False
    assert result.reservation_released is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False
    assert 'fixture-task' not in str(store.payload)


@pytest.mark.parametrize(
    'changes',
    [
        {'schema': 'kaori.automation.remote_runtime_measurement.v1'},
        {'state': 'revoked'},
        {'issuer_id': 7},
        {'issuer_id': 9},
        {'issuer_id': True},
        {'selector': {}},
        {'runtime_instance_ref': None},
        {'dispatch_provenance_ref': 'invalid'},
        {'cessation_evidence_ref': ''},
        {'worker_stopped_verified': True},
    ],
)
def test_signed_but_unqualified_claim_denies(store, changes):
    store.files[store.name] = store.sign(store.payload | changes)
    assert _review(store) is None


@pytest.mark.parametrize(
    'field,offset',
    [
        ('ceased_at', -21),
        ('ceased_at', 10),
        ('observed_at', -61),
        ('observed_at', 10),
        ('issued_at', 10),
        ('expires_at', -1),
        ('expires_at', 301),
    ],
)
def test_claim_timestamp_denial(store, field, offset):
    payload = store.payload | {field: (store.now + timedelta(seconds=offset)).isoformat()}
    store.files[store.name] = store.sign(payload)
    assert _review(store) is None


@pytest.mark.parametrize(
    'changes',
    [
        {'attempt_count': 0},
        {'attempt_count': True},
        {'attempt_count': 2},
        {'status': 'queued'},
        {'status': 'succeeded'},
        {'status': 'cancel_requested'},
        {'started_at': None},
        {'heartbeat_at': None},
        {'celery_task_id': 'foreign-task'},
        {'parameter_fingerprint': 'f' * 64},
        {'requested_by_user_id': 9},
    ],
)
def test_claim_cannot_transfer_to_different_run_state(store, changes):
    for field, value in changes.items():
        setattr(store.run, field, value)
    assert _review(store) is None


def test_missing_separate_pin_and_invalid_signature_denied(store):
    store.files[store.name] = store.sign(store.payload, Ed25519PrivateKey.generate())
    assert _review(store) is None
    store.files[store.name] = store.sign(store.payload)
    store.files['runtime-root.pub'] = store.files.pop('cessation-root.pub')
    assert _review(store) is None


def test_receipt_revoked_between_reads_denies(store, monkeypatch):
    reads = 0

    def read(name):
        nonlocal reads
        if name == store.name:
            reads += 1
            if reads == 2:
                return None
        return store.files.get(name)

    monkeypatch.setattr(service, '_read_claim_file', read)
    assert _review(store) is None


def test_permission_and_original_requester_denied(store, monkeypatch):
    assert _review(store, actor=7) is None
    monkeypatch.setattr(service, 'lock_explicit_permissions', lambda *args: False)
    assert _review(store) is None


@pytest.mark.parametrize('failure', [None, 'before_hold', 'missing_claim', 'hold_drift', 'claim_drift'])
def test_held_run_claim_requires_current_hold_and_post_hold_observation(store, monkeypatch, failure):
    recorded = store.now - timedelta(seconds=6)
    if failure == 'before_hold':
        recorded = store.now - timedelta(seconds=4)
    hold = {'recorded_at': recorded.isoformat(), 'status': 'recovery_required'}
    final_hold = {**hold, 'status': 'foreign'} if failure == 'hold_drift' else hold
    holds = iter((hold, final_hold))
    monkeypatch.setattr(service, 'review_current_recovery_hold', lambda **kwargs: next(holds))
    claim = _review(store)
    assert claim is not None
    final_claim = None if failure == 'claim_drift' else claim
    claims = iter((None if failure == 'missing_claim' else claim, final_claim))
    monkeypatch.setattr(service, 'review_run_cessation_claim', lambda **kwargs: next(claims))
    result = service.review_held_run_cessation_claim(reservation_id=store.reservation, owner_id=9)
    if failure is not None:
        assert result is None
        return
    assert result is not None
    assert result.hold_fingerprint == service.payload_fingerprint(hold)
    assert result.claim_fingerprint == claim.fingerprint
    assert result.worker_stopped_verified is False
    assert result.reservation_released is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False
