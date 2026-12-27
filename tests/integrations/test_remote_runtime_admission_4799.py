"""Synthetic independent runtime admission; no worker, provider or VM access."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_runtime_admission as service
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_OPERATION
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence
from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimePreparation
from tests.integrations.test_remote_result_handoff_5555 import _TARGETS

_SCOPE = dict(
    connection_id=31,
    maker_id=7,
    checker_id=9,
    request_fingerprint='a' * 64,
    worker_identity='automation@fixture',
    runtime_identity='container:fixture',
)


@pytest.fixture
def evidence(monkeypatch):
    now = datetime.now(UTC)
    measurement = RuntimeMeasurementEvidence('b' * 64, now - timedelta(seconds=2), now + timedelta(seconds=50))
    prepared = RemoteRuntimePreparation('c' * 64, _TARGETS, measurement, now + timedelta(seconds=45))
    monkeypatch.setattr(service, '_read_preparation_pass', lambda *args, **scope: (None, None, prepared))
    signer = Ed25519PrivateKey.generate()
    pins = {
        'runtime-admission-root.pub': signer.public_key().public_bytes_raw().hex().encode(),
        'runtime-root.pub': Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex().encode(),
    }
    selector = {
        **_SCOPE,
        'repository': 'OXY7O/kaori-operations',
        'profile_sha': SOURCE_CANDIDATE_SHA,
        'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
        'operation': REMOTE_OPERATION,
        'preparation_fingerprint': prepared.fingerprint,
        'measurement_fingerprint': measurement.fingerprint,
    }
    name = 'runtime-admission-' + sha256(canonical_statement(selector)).hexdigest() + '.json'
    payload = {
        'schema': 'kaori.automation.remote_runtime_admission.v1',
        'state': 'read_only_activation_approved',
        'selector': selector,
        'issuer_id': 12,
        'source_acceptance_ref': 'd' * 64,
        'target_authority_ref': 'e' * 64,
        'issued_at': (now - timedelta(seconds=1)).isoformat(),
        'expires_at': (now + timedelta(seconds=30)).isoformat(),
    }

    def read(_root, filename):
        if filename == name:
            return canonical_statement(
                {'payload': payload, 'signature': signer.sign(canonical_statement(payload)).hex()}
            )
        return pins.get(filename)

    monkeypatch.setattr(service, 'read_authority_file', read)
    return prepared, payload, pins


def test_exact_independent_receipt_returns_evidence_not_a_run_permit(evidence):
    prepared, _, _ = evidence
    result = service.read_current_remote_runtime_admission(**_SCOPE)
    assert result is not None
    assert result.preparation_fingerprint == prepared.fingerprint
    assert result.execution_authorized is False
    assert result.mutation_authorized is False


@pytest.mark.parametrize(
    'change',
    [
        {'issuer_id': 7},
        {'issuer_id': 9},
        {'issuer_id': True},
        {'source_acceptance_ref': ''},
        {'target_authority_ref': ''},
        {'state': 'apply_approved'},
        {'execution_authorized': True},
    ],
)
def test_wrong_independent_authority_or_scope_denies(evidence, change):
    _, payload, _ = evidence
    payload.update(change)
    assert service.read_current_remote_runtime_admission(**_SCOPE) is None


@pytest.mark.parametrize(
    'field', ['remote_candidate_sha', 'measurement_fingerprint', 'operation', 'request_fingerprint']
)
def test_signed_selector_drift_denies(evidence, field):
    _, payload, _ = evidence
    payload['selector'][field] = 'f' * 64
    assert service.read_current_remote_runtime_admission(**_SCOPE) is None


def test_same_key_cannot_measure_and_admit(evidence):
    _, _, pins = evidence
    pins['runtime-root.pub'] = pins['runtime-admission-root.pub']
    assert service.read_current_remote_runtime_admission(**_SCOPE) is None


def test_expiry_cannot_exceed_current_preparation(evidence):
    preparation, payload, _ = evidence
    payload['expires_at'] = (preparation.expires_at + timedelta(seconds=1)).isoformat()
    assert service.read_current_remote_runtime_admission(**_SCOPE) is None


def test_final_preparation_drift_denies(evidence, monkeypatch):
    prepared, _, _ = evidence
    reads = iter((prepared, replace(prepared, fingerprint='a' * 64)))
    monkeypatch.setattr(service, '_read_preparation_pass', lambda *args, **scope: (None, None, next(reads)))
    assert service.read_current_remote_runtime_admission(**_SCOPE) is None


def test_removed_receipt_during_final_readback_denies(evidence, monkeypatch):
    read = service.read_authority_file
    seen = False

    def revoke(root, filename):
        nonlocal seen
        if filename.endswith('.json'):
            if seen:
                return None
            seen = True
        return read(root, filename)

    monkeypatch.setattr(service, 'read_authority_file', revoke)
    assert service.read_current_remote_runtime_admission(**_SCOPE) is None


def test_verifier_rejects_a_validly_shaped_but_wrong_signature(evidence, monkeypatch):
    read = service.read_authority_file

    def wrong_key(root, filename):
        if filename == 'runtime-admission-root.pub':
            return Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex().encode()
        return read(root, filename)

    monkeypatch.setattr(service, 'read_authority_file', wrong_key)
    assert service.read_current_remote_runtime_admission(**_SCOPE) is None


def test_missing_measurement_trust_root_denies(evidence):
    _, _, pins = evidence
    del pins['runtime-root.pub']
    assert service.read_current_remote_runtime_admission(**_SCOPE) is None


def test_transition_signer_cannot_also_admit_runtime(evidence):
    _, _, pins = evidence
    pins['transition-root.pub'] = pins['runtime-admission-root.pub']
    assert service.read_current_remote_runtime_admission(**_SCOPE) is None
