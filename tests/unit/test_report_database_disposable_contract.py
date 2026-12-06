"""Local Docker orchestration boundaries for the explicit Report fixture."""

from unittest.mock import Mock

import pytest

from scripts.devcontainer import qualify_report_database_storage as fixture


def test_image_reference_resolves_to_immutable_local_id(monkeypatch):
    digest = 'sha256:' + 'a' * 64
    checked = Mock(return_value=(digest + '\n').encode())
    monkeypatch.setattr(fixture, 'checked', checked)
    assert fixture.image_id('trusted-local-image') == digest
    checked.assert_called_once_with(
        [
            'docker',
            'image',
            'inspect',
            '--format',
            '{{.Id}}',
            'trusted-local-image',
        ]
    )


@pytest.mark.parametrize('output', [b'', b'latest', b'sha256:short', b'sha256:' + b'g' * 64])
def test_invalid_image_identity_fails_closed(monkeypatch, output):
    monkeypatch.setattr(fixture, 'checked', Mock(return_value=output))
    with pytest.raises(ValueError):
        fixture.image_id('local-image')


def test_fixture_requires_negative_controls_and_cleanup():
    assert len(set(fixture.MARKERS)) == len(fixture.MARKERS)
    assert {'WRONG_REVISION_DENIED', 'WRONG_KEYRING_DENIED', 'ARTIFACT_CLEANUP'} <= set(fixture.MARKERS)
    assert fixture.MARKERS[-1] == 'REPORT_DATABASE_ADAPTER_QUALIFICATION'


def test_fixture_requires_canonical_completion_and_initial_preflight():
    assert {
        'CANONICAL_CANDIDATE_TASK',
        'CANONICAL_COMMITTED_PROOF',
        'INITIAL_ACTIVATION_PREFLIGHT',
        'ACTIVE_JOB_PREFLIGHT_DENIED',
        'HISTORICAL_S3_PREFLIGHT_DENIED',
    } <= set(fixture.MARKERS)


def test_fixture_requires_actual_broker_and_separate_consumer_evidence():
    assert {
        'ACTUAL_BROKER_DISPATCH',
        'S3_CONSUMER_CONVERGENCE',
        'RETAINED_READER_CONSUMER_CONVERGENCE',
    } <= set(fixture.MARKERS)


def test_fixture_requires_fresh_and_recurrent_profile_readiness():
    assert {
        'S3_STRICT_READINESS',
        'RETAINED_READER_STRICT_READINESS',
        'S3_RECURRENT_PROFILE_READINESS',
    } <= set(fixture.MARKERS)


def test_fixture_requires_independent_report_recovery():
    assert {
        'RECOVERY_LOCAL_CHECKPOINT',
        'RECOVERY_POSTGRES_RESTORE',
        'RECOVERY_RETAINED_READER',
        'RECOVERY_WRONG_KEYRING_DENIED',
    } <= set(fixture.MARKERS)
