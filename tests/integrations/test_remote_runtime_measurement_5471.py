"""Signed external EE measurement evidence; no actual worker or SSH admission."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_runtime_measurement as service
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA

_NOW = datetime(2026, 11, 29, 1, tzinfo=UTC)
_FLAGS = {
    'runtime_activation_authorized': False,
    'execution_authorized': False,
    'mutation_authorized': False,
}
_SCOPE = {
    'connection_id': 31,
    'maker_id': 7,
    'checker_id': 9,
    'request_fingerprint': 'a' * 64,
    'worker_identity': 'automation@fixture',
    'runtime_identity': 'container:fixture',
}


@pytest.fixture
def store(monkeypatch):
    request = {
        **_FLAGS,
        'connection_id': 31,
        'requested_by': 7,
        'request_fingerprint': 'a' * 64,
        'profile_sha': SOURCE_CANDIDATE_SHA,
        'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
        'execution_environment_digest': 'sha256:' + 'b' * 64,
        'inventory_fingerprint': 'c' * 64,
        'host_registry_fingerprint': 'd' * 64,
        'access_fingerprint': 'e' * 64,
        'expires_at': (_NOW + timedelta(minutes=2)).isoformat(),
    }
    ack = {
        **_FLAGS,
        'connection_id': 31,
        'requested_by': 7,
        'acknowledged_by': 9,
        'request_fingerprint': 'a' * 64,
        'acknowledgement_fingerprint': 'f' * 64,
        'acknowledged_at': (_NOW - timedelta(seconds=30)).isoformat(),
        'expires_at': request['expires_at'],
    }
    selector = service._selector(request, ack, **_SCOPE)
    assert selector is not None
    payload = {
        'schema': service._SCHEMA,
        'state': 'active',
        'selector': selector,
        'measured_image_digest': request['execution_environment_digest'],
        'measurement_evidence_ref': '1' * 64,
        'provenance_evidence_ref': '2' * 64,
        'target_authority_ref': '3' * 64,
        'measurer_id': 11,
        'measured_at': (_NOW - timedelta(seconds=10)).isoformat(),
        'issued_at': (_NOW - timedelta(seconds=5)).isoformat(),
        'expires_at': (_NOW + timedelta(minutes=1)).isoformat(),
    }
    key = Ed25519PrivateKey.generate()
    name = 'measurement-' + sha256(canonical_statement(selector)).hexdigest() + '.json'

    def sign(fields, signer=key):
        return canonical_statement(
            {
                'payload': fields,
                'signature': signer.sign(canonical_statement(fields)).hex(),
            }
        )

    files = {'runtime-root.pub': key.public_key().public_bytes_raw().hex().encode('ascii'), name: sign(payload)}
    state = SimpleNamespace(request=request, ack=ack, payload=payload, sign=sign, files=files, name=name)
    monkeypatch.setattr(service, '_read_measurement_file', files.get)
    monkeypatch.setattr(
        service,
        'review_current_activation_snapshot',
        lambda **kwargs: (None, state.request, state.ack) if state.request and state.ack else None,
    )
    return state


def _resolve(**changes):
    return service.resolve_remote_runtime_measurement(**(_SCOPE | {'now': _NOW} | changes))


def test_signed_measurement_is_bounded_non_authorizing_evidence(store):
    result = _resolve()
    assert result is not None
    assert result.fingerprint == sha256(store.files[store.name]).hexdigest()
    assert result.expires_at == _NOW + timedelta(seconds=50)
    assert result.runtime_activation_authorized is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False


@pytest.mark.parametrize(
    'changes',
    [
        {'state': 'revoked'},
        {'schema': 'kaori.automation.remote_worker_review.v1'},
        {'measurer_id': 7},
        {'measurer_id': 9},
        {'measurer_id': True},
        {'measured_image_digest': 'sha256:' + '0' * 64},
        {'measurement_evidence_ref': ''},
        {'provenance_evidence_ref': 'unknown'},
        {'target_authority_ref': None},
        {'selector': {}},
        {'measured_at': (_NOW - timedelta(seconds=61)).isoformat()},
        {'measured_at': (_NOW + timedelta(seconds=1)).isoformat()},
        {'issued_at': (_NOW + timedelta(seconds=1)).isoformat()},
        {'expires_at': _NOW.isoformat()},
        {'expires_at': (_NOW + timedelta(minutes=3)).isoformat()},
        {'execution_authorized': True},
    ],
)
def test_even_signed_drift_or_invalid_measurement_denies(store, changes):
    store.files[store.name] = store.sign(store.payload | changes)
    assert _resolve() is None


def test_signature_and_separate_pin_are_required(store):
    store.files[store.name] = store.sign(store.payload, Ed25519PrivateKey.generate())
    assert _resolve() is None
    store.files[store.name] = store.sign(store.payload)
    store.files['root.pub'] = store.files.pop('runtime-root.pub')
    assert _resolve() is None


@pytest.mark.parametrize(
    'changes',
    [
        {'worker_identity': 'automation@other'},
        {'runtime_identity': 'container:other'},
        {'connection_id': 32},
        {'checker_id': 8},
        {'maker_id': 9},
        {'request_fingerprint': '0' * 64},
    ],
)
def test_receipt_cannot_transfer_to_other_scope(store, changes):
    assert _resolve(**changes) is None


@pytest.mark.parametrize('key', ['inventory_fingerprint', 'host_registry_fingerprint', 'access_fingerprint'])
def test_current_request_drift_denies(store, key):
    store.request[key] = '0' * 64
    assert _resolve() is None


def test_revoked_or_changed_acknowledgement_denies(store, monkeypatch):
    ack = store.ack
    store.ack = None
    assert _resolve() is None
    store.ack = ack | {'acknowledgement_fingerprint': '0' * 64}
    assert _resolve() is None
    replies = iter((ack, None))
    monkeypatch.setattr(
        service,
        'review_current_activation_snapshot',
        lambda **kwargs: (None, store.request, value) if (value := next(replies)) is not None else None,
    )
    assert _resolve() is None


def test_measurement_expiry_cannot_be_extended_by_receipt(store):
    assert _resolve(now=_NOW + timedelta(seconds=50)) is None


def test_receipt_wire_must_be_canonical(store):
    store.files[store.name] = store.files[store.name].replace(b'{"payload":', b'{"payload": {}, "payload":')
    assert _resolve() is None


def test_receipt_revoked_during_ledger_readback_denies(store, monkeypatch):
    replies = iter((store.ack, store.ack))

    def read_ack(**kwargs):
        ack = next(replies)
        if ack is not None and getattr(read_ack, 'called', False):
            store.files.pop(store.name)
        read_ack.called = True
        return ack

    monkeypatch.setattr(
        service,
        'review_current_activation_snapshot',
        lambda **kwargs: (None, store.request, value) if (value := read_ack(**kwargs)) is not None else None,
    )
    assert _resolve() is None


def test_measurement_independently_reloads_locked_snapshot_twice(store, monkeypatch):
    calls = []

    def snapshot(**kwargs):
        calls.append(kwargs)
        return None, dict(store.request), dict(store.ack)

    def obsolete(**kwargs):
        pytest.fail('nested duplicate source qualification')

    monkeypatch.setattr(service, 'review_current_activation_snapshot', snapshot, raising=False)
    monkeypatch.setattr(service, 'review_current_activation_request', obsolete, raising=False)
    monkeypatch.setattr(service, 'review_current_activation_acknowledgement', obsolete, raising=False)
    result = _resolve()
    assert result is not None
    assert result.expires_at == _NOW + timedelta(seconds=50)
    assert len(calls) == 2
