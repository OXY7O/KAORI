"""Locked preparation composition; no activation, live authority or provider."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation import remote_runtime_preparation as service
from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent, _SourceOnlyRuntimeScope
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence
from tests.integrations.test_remote_result_handoff_5555 import _TARGETS

_SCOPE = {
    'connection_id': 31,
    'maker_id': 7,
    'checker_id': 9,
    'request_fingerprint': 'a' * 64,
    'worker_identity': 'automation@fixture',
    'runtime_identity': 'container:fixture',
}


@pytest.fixture
def preparation(monkeypatch):
    now = datetime.now(UTC)
    intent = SourceOnlyActivationIntent(
        31,
        7,
        SOURCE_CANDIDATE_SHA,
        'sha256:' + 'b' * 64,
        'c' * 64,
        'd' * 64,
        'e' * 64,
        now + timedelta(minutes=2),
    )
    state = SimpleNamespace(
        scope=_SourceOnlyRuntimeScope(intent, _TARGETS),
        request={
            **service._selector(intent),
            'request_fingerprint': _SCOPE['request_fingerprint'],
            'expires_at': intent.expires_at.isoformat(),
        },
        ack={'request_fingerprint': _SCOPE['request_fingerprint'], 'acknowledgement_fingerprint': 'f' * 64},
        measurement=RuntimeMeasurementEvidence('1' * 64, now - timedelta(seconds=1), now + timedelta(seconds=40)),
    )
    monkeypatch.setattr(
        service,
        'db',
        SimpleNamespace(
            session=lambda: SimpleNamespace(
                in_transaction=lambda: True,
                new=set(),
                dirty=set(),
                deleted=set(),
                get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name='postgresql')),
                execute=lambda statement: SimpleNamespace(scalar_one=lambda: 'read committed'),
            )
        ),
    )
    monkeypatch.setattr(service, 'review_current_activation_request', lambda **kwargs: state.request)
    monkeypatch.setattr(service, 'review_current_activation_acknowledgement', lambda **kwargs: state.ack)
    monkeypatch.setattr(service, '_review_source_only_runtime_scope', lambda **kwargs: state.scope)
    monkeypatch.setattr(service, 'resolve_remote_runtime_measurement', lambda **kwargs: state.measurement)
    return state


def test_preparation_preserves_distinct_fingerprint_and_expiry(preparation):
    result = service.resolve_current_runtime_preparation(**_SCOPE)
    assert result is not None
    assert result.fingerprint != preparation.scope.intent.access_fingerprint
    assert result.targets == _TARGETS
    assert result.expires_at == preparation.measurement.expires_at
    assert result.runtime_activation_authorized is False
    assert result.execution_authorized is False
    assert result.mutation_authorized is False


@pytest.mark.parametrize('missing', ['scope', 'request', 'ack', 'measurement'])
def test_missing_current_prerequisite_denies(preparation, missing):
    setattr(preparation, missing, None)
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_source_only_fingerprint_drift_denies(preparation):
    preparation.scope = replace(
        preparation.scope, intent=replace(preparation.scope.intent, access_fingerprint='9' * 64)
    )
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_missing_target_denies(preparation):
    preparation.scope = replace(preparation.scope, targets=_TARGETS[:-1])
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_changed_target_during_final_readback_denies(preparation, monkeypatch):
    changed = replace(_TARGETS[0], asset_id='00000000-0000-4000-8000-000000000099')
    replies = iter((preparation.scope, replace(preparation.scope, targets=(changed, *_TARGETS[1:]))))
    monkeypatch.setattr(service, '_review_source_only_runtime_scope', lambda **kwargs: next(replies))
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_revoked_ack_during_final_readback_denies(preparation, monkeypatch):
    replies = iter((preparation.ack, None))
    monkeypatch.setattr(service, 'review_current_activation_acknowledgement', lambda **kwargs: next(replies))
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_expired_measurement_denies(preparation):
    preparation.measurement = replace(preparation.measurement, expires_at=datetime.now(UTC))
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_changed_measurement_during_final_readback_denies(preparation, monkeypatch):
    replies = iter((preparation.measurement, replace(preparation.measurement, fingerprint='9' * 64)))
    monkeypatch.setattr(service, 'resolve_remote_runtime_measurement', lambda **kwargs: next(replies))
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None


def test_non_postgresql_transaction_denied(preparation, monkeypatch):
    session = service.db.session()
    session.get_bind = lambda: SimpleNamespace(dialect=SimpleNamespace(name='sqlite'))
    monkeypatch.setattr(service.db, 'session', lambda: session)
    assert service.resolve_current_runtime_preparation(**_SCOPE) is None
