"""Synthetic independent public-key custody tests; no actual authority mount."""

from __future__ import annotations

from dataclasses import asdict
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.infrastructure_automation import remote_result_key as service
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence
from app.infrastructure_automation.source import AutomationPilotDenied
from app.integrations.secrets_management.secrets_pki.providers.credential_version_proof import canonical_statement
from tests.integrations.test_remote_result_handoff_5555 import _BINDING, _NOW, _TARGETS, _payload, _wire


@pytest.fixture
def authority(monkeypatch):
    root, result = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    measurement = RuntimeMeasurementEvidence(
        _BINDING.runtime_evidence_fingerprint, _NOW - timedelta(seconds=1), _NOW + timedelta(seconds=59)
    )
    payload = {
        'schema': 'kaori.automation.remote_result_key.v1',
        'state': 'active',
        'binding': asdict(_BINDING),
        'public_key': result.public_key().public_bytes_raw().hex(),
        'issued_at': _NOW.isoformat(),
        'expires_at': (_NOW + timedelta(seconds=50)).isoformat(),
    }
    name = 'result-key-' + sha256(canonical_statement(asdict(_BINDING))).hexdigest() + '.json'
    files = {'runtime-root.pub': root.public_key().public_bytes_raw().hex().encode(), name: _wire(root, payload)}
    monkeypatch.setattr(service, 'read_authority_file', lambda directory, filename: files.get(filename))
    facts = _payload()
    facts['expires_at'] = (_NOW + timedelta(seconds=40)).isoformat()
    return root, result, measurement, payload, name, files, facts


def _verify(authority, **overrides):
    _, result, measurement, _, _, _, facts = authority
    kwargs = {
        'wire': _wire(result, facts),
        'binding': _BINDING,
        'measurement': measurement,
        'targets': _TARGETS,
        'not_before': _NOW - timedelta(seconds=1),
        'not_after': _NOW + timedelta(minutes=3),
        'now': _NOW,
    }
    return service.verify_independently_bound_result(**{**kwargs, **overrides})


def test_independent_key_qualifies_partial_facts(authority):
    result = _verify(authority)
    assert len(result.facts.hosts) == 3
    assert result.execution_authorized is False


@pytest.mark.parametrize('failure', ['missing', 'revoked', 'wrong_root', 'root_reused', 'foreign', 'expired'])
def test_invalid_authority_denied(authority, failure):
    root, _, _, payload, name, files, _ = authority
    if failure == 'missing':
        del files[name]
    elif failure == 'wrong_root':
        files['runtime-root.pub'] = Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex().encode()
    else:
        if failure == 'revoked':
            payload['state'] = 'revoked'
        elif failure == 'root_reused':
            payload['public_key'] = root.public_key().public_bytes_raw().hex()
        elif failure == 'foreign':
            payload['binding']['attempt_nonce'] = 'c' * 64
        else:
            payload['expires_at'] = _NOW.isoformat()
        files[name] = _wire(root, payload)
    with pytest.raises(AutomationPilotDenied):
        _verify(authority)


def test_result_cannot_outlive_receipt(authority):
    _, result, _, _, _, _, facts = authority
    facts['expires_at'] = (_NOW + timedelta(seconds=55)).isoformat()
    with pytest.raises(AutomationPilotDenied):
        _verify(authority, wire=_wire(result, facts))


def test_result_signed_by_unbound_key_denied(authority):
    with pytest.raises(AutomationPilotDenied):
        _verify(authority, wire=_wire(Ed25519PrivateKey.generate(), authority[-1]))


def test_revocation_during_verification_denied(authority, monkeypatch):
    original = service.verify_remote_result_handoff

    def verify(*args, **kwargs):
        result = original(*args, **kwargs)
        del authority[5][authority[4]]
        return result

    monkeypatch.setattr(service, 'verify_remote_result_handoff', verify)
    with pytest.raises(AutomationPilotDenied):
        _verify(authority)
