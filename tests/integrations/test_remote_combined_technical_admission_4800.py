"""Exact source-bound signed freshness and single-attempt intent fixtures."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_combined_technical_result_4800 import _binding
from test_remote_technical_signed_handoff_4800 import _NOW, _TARGETS, _envelope

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_admission import (
    CombinedAttemptEvidence,
    combined_attempt_scope,
    combined_intent_role_statement,
    verify_combined_attempt_admission,
)
from app.infrastructure_automation.source import AutomationPilotDenied

_FRESH = _NOW + timedelta(seconds=60)
_CEILING = _FRESH + timedelta(seconds=90)


def _fixture(
    binding, *, now=_NOW, observer=None, observer_ref=None, maker=None, checker=None, maker_ref=None, checker_ref=None
):
    fresh = now + timedelta(seconds=60)
    ceiling = fresh + timedelta(seconds=90)
    observer = observer or Ed25519PrivateKey.generate()
    observer_ref = observer_ref or 'a' * 64
    maker = maker or Ed25519PrivateKey.generate()
    checker = checker or Ed25519PrivateKey.generate()
    maker_ref = maker_ref or 'c' * 64
    checker_ref = checker_ref or 'd' * 64
    scope = combined_attempt_scope(binding, _TARGETS)
    measurement = {
        'schema': 'kaori.automation.combined_technical_measurement.v1',
        'scope': scope,
        'observer_authority_ref': observer_ref,
        'native_measurement_ref': 'b' * 64,
        'measured_at': now.isoformat(),
        'freshness_expires_at': fresh.isoformat(),
        'runtime_activation_authorized': False,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    measurement_wire = _envelope(measurement, observer)
    fingerprint = sha256(measurement_wire).hexdigest()
    intent = {
        'schema': 'kaori.automation.combined_technical_attempt_intent.v1',
        'scope': scope,
        'measurement_fingerprint': fingerprint,
        'maker_authority_ref': maker_ref,
        'checker_authority_ref': checker_ref,
        'checker_id': binding.actor_id + 1,
        'freshness_expires_at': fresh.isoformat(),
        'not_after': ceiling.isoformat(),
        'max_seconds': 90,
        'use_limit': 1,
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    binding = replace(
        binding,
        runtime_evidence_fingerprint=fingerprint,
        attempt_authority_fingerprint=sha256(canonical_statement(intent)).hexdigest(),
    )
    evidence = CombinedAttemptEvidence(
        observer.public_key().public_bytes_raw(),
        maker.public_key().public_bytes_raw(),
        checker.public_key().public_bytes_raw(),
        observer_ref,
        maker_ref,
        checker_ref,
        binding.actor_id + 1,
        ceiling,
        measurement_wire,
        canonical_statement(intent),
        maker.sign(combined_intent_role_statement(intent, 'maker')),
        checker.sign(combined_intent_role_statement(intent, 'checker')),
    )
    return binding, evidence, measurement, intent, observer, maker, checker


@pytest.fixture
def prepared():
    return _fixture(_binding())


def _verify(prepared, **overrides):
    binding, evidence, *_ = prepared
    values = dict(binding=binding, targets=_TARGETS, evidence=evidence, consumed_at=_NOW + timedelta(seconds=3))
    values.update(overrides)
    return verify_combined_attempt_admission(**values)


def test_freshness_consumption_creates_single_bounded_combined_attempt(prepared):
    result = _verify(prepared)
    assert result.consumed_at == _NOW + timedelta(seconds=3)
    assert result.freshness_expires_at == _FRESH
    assert result.expires_at == _NOW + timedelta(seconds=93)
    assert result.use_limit == 1
    assert result.execution_authorized is False and result.mutation_authorized is False


@pytest.mark.parametrize(
    'drift',
    [
        'measurement_expired',
        'checker_is_maker',
        'same_key',
        'wrong_observer',
        'wrong_binding',
        'deadline',
        'old_schema',
        'old_intent',
        'too_long',
        'replay_limit',
        'authority_ref',
    ],
)
def test_stale_foreign_or_broadened_authority_is_refused(prepared, drift):
    binding, evidence, measurement, intent, observer, maker, checker = prepared
    kwargs = {}
    if drift == 'measurement_expired':
        kwargs['consumed_at'] = _FRESH
    elif drift == 'checker_is_maker':
        evidence = replace(evidence, checker_id=binding.actor_id)
    elif drift == 'same_key':
        evidence = replace(evidence, checker_key=evidence.maker_key)
    elif drift == 'wrong_observer':
        evidence = replace(evidence, observer_key=maker.public_key().public_bytes_raw())
    elif drift == 'wrong_binding':
        binding = replace(binding, worker_review_fingerprint='e' * 64)
    elif drift == 'deadline':
        evidence = replace(evidence, authority_not_after=_NOW + timedelta(seconds=2))
    elif drift == 'old_schema':
        measurement['schema'] = 'kaori.automation.remote_measurement.v1'
        wire = _envelope(measurement, observer)
        binding = replace(binding, runtime_evidence_fingerprint=sha256(wire).hexdigest())
        intent['measurement_fingerprint'] = binding.runtime_evidence_fingerprint
        evidence = replace(evidence, measurement_wire=wire)
    elif drift == 'old_intent':
        intent['schema'] = 'kaori.automation.read_only_attempt_intent.v1'
    elif drift == 'too_long':
        intent['max_seconds'] = 91
    elif drift == 'replay_limit':
        intent['use_limit'] = 2
    elif drift == 'authority_ref':
        intent['checker_authority_ref'] = 'e' * 64
    if drift in {'old_schema', 'old_intent', 'too_long', 'replay_limit', 'authority_ref'}:
        intent_wire = canonical_statement(intent)
        binding = replace(binding, attempt_authority_fingerprint=sha256(intent_wire).hexdigest())
        evidence = replace(
            evidence,
            intent_wire=intent_wire,
            maker_signature=maker.sign(combined_intent_role_statement(intent, 'maker')),
            checker_signature=checker.sign(combined_intent_role_statement(intent, 'checker')),
        )
    with pytest.raises(AutomationPilotDenied):
        _verify(prepared, binding=binding, evidence=evidence, **kwargs)
