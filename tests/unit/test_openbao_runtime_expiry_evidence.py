"""Metadata-only lifetime warning and audit boundary regressions (#5604)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_expiry_evidence as evidence
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import RuntimeExpiryObservation
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import ConsumerExpiry

CLUSTER = '12345678-1234-4234-9234-123456789abc'
REF = 'a' * 64
EXPECTED = {'ldap-workspace': ('ldap-1', REF)}


def test_stage_metadata_only(monkeypatch):
    stage = Mock()
    monkeypatch.setattr(evidence, 'stage_operational_activity', stage)
    now = datetime.now(UTC)
    row = ConsumerExpiry(
        'ldap-workspace',
        'ldap-1',
        CLUSTER,
        REF,
        RuntimeExpiryObservation('ldap-1', CLUSTER, REF, now, now + timedelta(hours=2)),
    )
    evidence.stage_lifetime_observation([row], cluster_id=CLUSTER, expected=EXPECTED)
    kwargs = stage.call_args.kwargs
    assert kwargs['delivery_policy'] == 'audit_only'
    assert kwargs['metadata']['state'] == 'rotation_due'
    assert set(kwargs['metadata']['consumers'][0]) == {
        'consumer',
        'scope',
        'delivery_ref',
        'state',
        'observed_at',
        'expires_at',
    }


def test_partial_scope_inventory_denied(monkeypatch):
    stage = Mock()
    monkeypatch.setattr(evidence, 'stage_operational_activity', stage)
    with pytest.raises(ValueError, match='inventory is unqualified'):
        evidence.stage_lifetime_observation(
            [],
            cluster_id=CLUSTER,
            expected={**EXPECTED, 'report-worker': ('report', REF)},
        )
    stage.assert_not_called()


@pytest.mark.parametrize(
    'age,remaining,ref,state',
    [
        (0, 3600, REF, 'rotation_due'),
        (0, -1, REF, 'expired'),
        (61, 3600, REF, 'unknown'),
        (0, 3600, 'b' * 64, 'unknown'),
        (0, 43200, REF, 'healthy'),
    ],
)
def test_latest_warning_projection(monkeypatch, age, remaining, ref, state):
    now = datetime.now(UTC)
    row = SimpleNamespace(
        metadata_json={
            'consumers': [
                {
                    'consumer': 'ldap-workspace',
                    'scope': 'ldap-1',
                    'delivery_ref': ref,
                    'observed_at': (now - timedelta(seconds=age)).isoformat(),
                    'expires_at': (now + timedelta(seconds=remaining)).isoformat(),
                }
            ]
        }
    )
    session = Mock()
    session.execute.return_value.scalar_one_or_none.return_value = row
    monkeypatch.setattr(evidence, 'db', SimpleNamespace(session=session))
    events = evidence.build_latest_lifetime_warnings(cluster_id=CLUSTER, expected=EXPECTED)
    if state == 'healthy':
        assert not events
    else:
        assert len(events) == 1
        assert events[0].payload['state'] == state
        assert events[0].event_key.endswith(f'{REF}:{state}')
        assert (
            evidence.build_latest_lifetime_warnings(cluster_id=CLUSTER, expected=EXPECTED)[0].event_key
            == events[0].event_key
        )
