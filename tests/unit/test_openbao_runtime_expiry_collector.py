"""Development collector boundaries; synthetic material only (#5604)."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_expiry_collector as collector
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import RuntimeExpiryObservation

CLUSTER = '12345678-1234-4234-9234-123456789abc'
ROSTER = ('report-workspace', 'report-maintenance', 'report-worker')


@pytest.fixture
def candidate(monkeypatch):
    refs = {consumer: f'{index + 1:064x}' for index, consumer in enumerate(ROSTER)}
    values = {
        consumer: collector.CurrentDelivery(refs[consumer], f'synthetic-{consumer}', f'accessor-{consumer}')
        for consumer in ROSTER
    }

    def lookup(**kwargs):
        now = datetime.now(UTC)
        return RuntimeExpiryObservation(
            kwargs['scope'], kwargs['cluster_id'], kwargs['delivery_ref'], now, now + timedelta(hours=12)
        )

    native = Mock(side_effect=lookup)
    monkeypatch.setattr(collector, 'observe_runtime_expiry', native)
    return refs, values, native


def collect(refs, read_current):
    return collector.collect_development_runtime_expiry(
        cluster_id=CLUSTER,
        active_scopes=frozenset({'report'}),
        delivery_refs=refs,
        read_current=read_current,
        token='synthetic-inspector',
    )


def test_exact_roster_and_private_accessor(candidate):
    refs, values, native = candidate
    rows = collect(refs, values.__getitem__)
    assert tuple(row.consumer for row in rows) == ROSTER
    assert all(row.observation is not None for row in rows)
    assert native.call_count == 3
    assert native.call_args_list[0].kwargs['expected_accessor'] == values['report-workspace'].accessor
    assert 'synthetic-' not in repr(rows)
    assert 'accessor-' not in repr(rows)


def test_incomplete_active_roster_denied_before_lookup(candidate):
    refs, values, native = candidate
    refs.pop('report-worker')
    with pytest.raises(ValueError, match='inventory is unqualified'):
        collect(refs, values.__getitem__)
    native.assert_not_called()


def test_missing_receipt_or_mismatched_generation_stays_unknown(candidate):
    refs, values, native = candidate
    values['report-worker'] = collector.CurrentDelivery(refs['report-worker'], 'synthetic-worker', None)
    values['report-workspace'] = collector.CurrentDelivery('f' * 64, 'synthetic-workspace', 'accessor')
    rows = collect(refs, values.__getitem__)
    assert {row.consumer for row in rows if row.observation is None} == {'report-worker', 'report-workspace'}
    assert native.call_count == 1


def test_generation_change_during_batch_invalidates_observation(candidate):
    refs, values, _ = candidate
    reads = {}

    def read(consumer):
        reads[consumer] = reads.get(consumer, 0) + 1
        if consumer == 'report-worker' and reads[consumer] > 1:
            return collector.CurrentDelivery(refs[consumer], 'successor', 'successor-accessor')
        return values[consumer]

    rows = collect(refs, read)
    assert {row.consumer for row in rows if row.observation is None} == {'report-worker'}


def test_duplicate_delivery_invalidates_both(candidate):
    refs, values, _ = candidate
    original = values['report-workspace']
    values['report-worker'] = collector.CurrentDelivery(refs['report-worker'], original.secret_id, original.accessor)
    rows = collect(refs, values.__getitem__)
    assert {row.consumer for row in rows if row.observation is None} == {'report-workspace', 'report-worker'}


def test_adapter_failure_does_not_leak_or_imply_expired(candidate):
    refs, values, _ = candidate

    def read(consumer):
        if consumer == 'report-workspace':
            raise RuntimeError('synthetic-private-error')
        return values[consumer]

    rows = collect(refs, read)
    assert rows[0].observation is None
    assert 'synthetic-private-error' not in repr(rows)


def test_fresh_local_no_file_readers_has_empty_roster(candidate):
    _, _, native = candidate
    reader = Mock()
    assert (
        collector.collect_development_runtime_expiry(
            cluster_id=CLUSTER,
            active_scopes=frozenset(),
            delivery_refs={},
            read_current=reader,
            token='synthetic-inspector',
        )
        == ()
    )
    reader.assert_not_called()
    native.assert_not_called()


def test_retired_registration_scope_denied(candidate):
    _, _, native = candidate
    with pytest.raises(ValueError, match='inventory is unqualified'):
        collector.collect_development_runtime_expiry(
            cluster_id=CLUSTER,
            active_scopes=frozenset({'registration'}),
            delivery_refs={},
            read_current=Mock(),
            token='synthetic-inspector',
        )
    native.assert_not_called()
