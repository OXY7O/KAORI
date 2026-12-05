"""Exact stage-only Run envelope, with no provider or database dependency."""

import pytest

from app.infrastructure_automation.kubernetes.run_envelope import matches_review_run_envelope

_RESERVATION = '00000000-0000-4000-8000-000000000001'
_PLAN = '00000000-0000-4000-8000-000000000002'
_FINGERPRINT = 'a' * 64
_EXPECTED = {
    'reservation_id': _RESERVATION,
    'plan_job_public_id': _PLAN,
    'plan_fingerprint': _FINGERPRINT,
}


def test_exact_redacted_envelope_matches():
    assert matches_review_run_envelope(dict(_EXPECTED), **_EXPECTED)


@pytest.mark.parametrize(
    'key,value',
    [
        ('credential', 'fixture-secret'),
        ('command', 'fixture-command'),
        ('execution_authorized', True),
        ('mutation_authorized', False),
        ('_progress', {}),
        ('inventory', {}),
        ('extra', None),
        ('reservation_id', _PLAN),
        ('reservation_id', True),
        ('plan_job_public_id', _RESERVATION),
        ('plan_job_public_id', None),
        ('plan_fingerprint', 'b' * 64),
        ('plan_fingerprint', 1),
    ],
)
def test_modified_or_expanded_payload_denies(key, value):
    assert not matches_review_run_envelope(_EXPECTED | {key: value}, **_EXPECTED)


@pytest.mark.parametrize('key', list(_EXPECTED))
def test_missing_field_denies(key):
    payload = dict(_EXPECTED)
    del payload[key]
    assert not matches_review_run_envelope(payload, **_EXPECTED)


@pytest.mark.parametrize(
    'key,value',
    [
        ('reservation_id', 'not-a-uuid'),
        ('reservation_id', None),
        ('plan_job_public_id', _PLAN.replace('-', '')),
        ('plan_job_public_id', 'A0000000-0000-4000-8000-000000000002'),
        ('plan_fingerprint', 'A' * 64),
        ('plan_fingerprint', 'a' * 63),
        ('plan_fingerprint', True),
    ],
)
def test_invalid_expected_identity_denies_even_when_payload_agrees(key, value):
    invalid = _EXPECTED | {key: value}
    assert not matches_review_run_envelope(invalid, **invalid)


@pytest.mark.parametrize('payload', [None, [], 'fixture', True])
def test_wrong_payload_type_denies(payload):
    assert not matches_review_run_envelope(payload, **_EXPECTED)
