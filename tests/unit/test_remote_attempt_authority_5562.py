from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.infrastructure_automation.remote_attempt_authority import (
    attempt_intent_wire,
    build_attempt_intent,
    consume_attempt_intent,
    consumed_attempt_current,
    consumed_attempt_wire,
    decode_attempt_intent,
    decode_consumed_attempt,
)
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence

NOW = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
MEASUREMENT = RuntimeMeasurementEvidence('1' * 64, NOW, NOW + timedelta(seconds=60))
SELECTORS = dict(
    request_fingerprint='2' * 64,
    preparation_fingerprint='3' * 64,
    transition_fingerprint='4' * 64,
    target_authority_ref='5' * 64,
)


def intent(*, not_after=NOW + timedelta(seconds=180)):
    return build_attempt_intent(
        MEASUREMENT,
        **SELECTORS,
        authority_not_after=not_after,
        freshness_expires_at=MEASUREMENT.expires_at,
        now=NOW + timedelta(seconds=5),
    )


def consume(
    candidate, *, observed=NOW + timedelta(seconds=55), expected=None, authority_not_after=NOW + timedelta(seconds=180)
):
    return consume_attempt_intent(
        candidate,
        expected=expected or intent(not_after=authority_not_after),
        measurement=MEASUREMENT,
        consumed_at=observed,
        authority_not_after=authority_not_after,
        admission_fingerprint='6' * 64,
        transition_receipt_fingerprint='7' * 64,
    )


def test_freshness_and_attempt_deadline_are_separate_and_explicit():
    candidate = intent()
    assert candidate is not None
    assert candidate.not_after == NOW + timedelta(seconds=150)
    assert candidate.max_seconds == 90 and candidate.execution_authorized is False
    wire = attempt_intent_wire(candidate)
    assert decode_attempt_intent(wire) == candidate
    authority = consume(candidate)
    assert authority is not None
    assert authority.consumed_at == NOW + timedelta(seconds=55)
    assert authority.freshness_expires_at == MEASUREMENT.expires_at
    assert authority.expires_at == NOW + timedelta(seconds=145)
    assert authority.measurement_fingerprint == MEASUREMENT.fingerprint
    # Historical measurement alone cannot mint a new attempt after expiry.
    assert consume(candidate, observed=MEASUREMENT.expires_at) is None


def test_attempt_never_exceeds_signed_or_active_authority_bound():
    ceiling = NOW + timedelta(seconds=75)
    candidate = intent(not_after=ceiling)
    authority = consume(candidate, authority_not_after=ceiling)
    assert authority is not None and authority.expires_at == ceiling
    assert consume(candidate, authority_not_after=NOW + timedelta(seconds=50)) is None


@pytest.mark.parametrize(
    'field,value',
    [
        ('request_fingerprint', 'a' * 64),
        ('measurement_fingerprint', 'b' * 64),
        ('preparation_fingerprint', 'c' * 64),
        ('transition_fingerprint', 'd' * 64),
        ('target_authority_ref', 'e' * 64),
        ('max_seconds', 91),
        ('use_limit', 2),
        ('execution_authorized', True),
        ('mutation_authorized', True),
    ],
)
def test_exact_intent_denies_scope_or_policy_drift(field, value):
    candidate = intent()
    assert consume(replace(candidate, **{field: value})) is None


def test_cannot_build_from_expired_measurement_or_extend_measurement_policy():
    assert (
        build_attempt_intent(
            MEASUREMENT,
            **SELECTORS,
            authority_not_after=NOW + timedelta(minutes=10),
            freshness_expires_at=MEASUREMENT.expires_at,
            now=MEASUREMENT.expires_at,
        )
        is None
    )
    assert (
        build_attempt_intent(
            MEASUREMENT,
            **SELECTORS,
            authority_not_after=NOW + timedelta(minutes=10),
            freshness_expires_at=MEASUREMENT.expires_at + timedelta(seconds=1),
            now=NOW,
        )
        is None
    )


def test_consumed_wire_never_extends_attempt_or_activates_again():
    authority = consume(intent())
    assert authority is not None
    raw = consumed_attempt_wire(authority)
    assert decode_consumed_attempt(raw) == authority
    assert consumed_attempt_current(authority, now=MEASUREMENT.expires_at)
    assert not consumed_attempt_current(authority, now=authority.expires_at)
    assert not consumed_attempt_current(authority, now=authority.consumed_at - timedelta(microseconds=1))
    assert consume(intent(), observed=MEASUREMENT.expires_at) is None
    assert decode_consumed_attempt(raw + b' ') is None
    for invalid in (
        replace(authority, expires_at=authority.consumed_at + timedelta(seconds=91)),
        replace(authority, execution_authorized=True),
        replace(authority, mutation_authorized=True),
        replace(authority, consumed_at=authority.freshness_expires_at),
        replace(authority, transition_receipt_fingerprint=authority.admission_fingerprint),
    ):
        assert decode_consumed_attempt(consumed_attempt_wire(invalid)) is None


def test_legacy_signed_60_second_intent_cannot_gain_new_ninety_second_authority():
    candidate = intent()
    legacy = replace(candidate, max_seconds=60, not_after=MEASUREMENT.expires_at + timedelta(seconds=60))
    assert decode_attempt_intent(attempt_intent_wire(legacy)) == legacy
    assert consume(legacy) is None
    authority = consume(legacy, expected=legacy)
    assert authority is not None and authority.expires_at == authority.consumed_at + timedelta(seconds=60)
    assert consume(legacy, observed=MEASUREMENT.expires_at, expected=legacy) is None
