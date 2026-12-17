from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.intelligence import object_storage_recommendations as recommendations

_RULE_PREFIX = 'object_storage.forecast.capacity_exhaustion_'


def _evaluate(monkeypatch, days, growth, *, expired=False):
    now = datetime.now(UTC)
    snapshot = SimpleNamespace(
        payload_json={'forecast': {'days_to_capacity': days, 'growth_per_day': growth}},
        generated_at=now - timedelta(hours=1),
        expires_at=now + timedelta(hours=-1 if expired else 1),
    )
    query = Mock()
    query.filter_by.return_value.first.return_value = snapshot
    monkeypatch.setattr(recommendations, 'ObjectStorageForecastSnapshot', SimpleNamespace(query=query))
    return recommendations._forecast_findings(
        rules={f'{_RULE_PREFIX}{key}': {} for key in ('critical', 'review')},
        system=SimpleNamespace(id='storage-1', name='Storage One', environment='test'),
        provider_key='minio',
        provider_label='MinIO',
    )


@pytest.mark.parametrize(
    ('days', 'growth'),
    [
        (True, 1024),
        (20, True),
        (-1, 1024),
        (float('nan'), 1024),
        (20, float('inf')),
        (20, 10**400),
        (91, 1024),
        (20, 0),
        (None, 1024),
    ],
)
def test_invalid_or_out_of_scope_forecast_is_not_a_finding(monkeypatch, days, growth):
    assert _evaluate(monkeypatch, days, growth) == []


@pytest.mark.parametrize(('days', 'severity'), [(30, 'critical'), (30.1, 'review'), (90, 'review')])
def test_valid_forecast_keeps_existing_thresholds(monkeypatch, days, severity):
    [finding] = _evaluate(monkeypatch, days, 1024)
    assert finding['rule_key'] == f'{_RULE_PREFIX}{severity}:storage-1:30d'
    assert finding['evidence']['capacity_eta_days'] == days


def test_expired_forecast_is_not_a_finding(monkeypatch):
    assert _evaluate(monkeypatch, 20, 1024, expired=True) == []
