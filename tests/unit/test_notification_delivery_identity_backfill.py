"""Guard bounded Notification Delivery ledger backfill before runtime admission."""

from asyncio import CancelledError
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.extensions.db import db
from app.integrations.delivery.notification_channels import identity_backfill
from app.integrations.delivery.notification_channels.identity_backfill import (
    MAX_BACKFILL_BATCH_SIZE,
    _normalized_time,
    reconcile_delivery_identity_batch,
)
from app.models.notification_channel import NotificationChannel, NotificationDelivery, NotificationDeliveryIdentity
from app.models.rbac import Role
from app.models.user import User

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ('high_watermark', 'after_id', 'batch_size'),
    [
        (-1, 0, 250),
        (5, -1, 250),
        (5, 6, 250),
        (5, 0, 0),
        (5, 0, 1001),
    ],
)
def test_identity_backfill_rejects_invalid_windows_before_database_access(
    high_watermark: int,
    after_id: int,
    batch_size: int,
) -> None:
    with pytest.raises(ValueError):
        reconcile_delivery_identity_batch(
            high_watermark=high_watermark,
            after_id=after_id,
            batch_size=batch_size,
        )


def test_identity_backfill_normalizes_naive_utc_and_aware_timestamps() -> None:
    naive = datetime(2026, 10, 23, 7, 0, 0)
    aware = naive.replace(tzinfo=UTC)
    assert _normalized_time(naive) == aware
    assert _normalized_time(aware + timedelta(hours=1)) == aware + timedelta(hours=1)


def test_backfill_is_not_connected_to_transport_or_automatic_cleanup() -> None:
    assert MAX_BACKFILL_BATCH_SIZE == 1000
    source = (ROOT / 'app/integrations/delivery/notification_channels/identity_backfill.py').read_text()
    transport = (ROOT / 'app/integrations/delivery/notification_channels/service.py').read_text()
    archive = (ROOT / 'app/platform_operations/data_lifecycle/retention/domains/notification_delivery.py').read_text()
    assert 'apply: bool = False' in source
    assert 'high_watermark: int' in source
    assert 'after_id: int = 0' in source
    assert '.limit(batch_size + 1)' in source
    assert 'statement.on_conflict_do_nothing(' in source
    assert 'Concurrent identity conflict; rolling back backfill page.' in source
    assert 'db.session.rollback()' in source
    assert 'db.session.commit()' in source
    assert 'IdentityBackfill' not in transport
    assert 'reconcile_delivery_identity_batch' not in transport
    assert 'cleanup_supported = False' in archive
    assert 'NotificationDelivery.query.delete(' not in source


@pytest.mark.parametrize('failure', ('cancelled_commit', 'invalid_rowcount'))
def test_backfill_apply_discards_an_incomplete_page_without_changing_source(monkeypatch, failure):
    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    db.init_app(app)
    with app.app_context():
        models = (Role, User, NotificationChannel, NotificationDelivery, NotificationDeliveryIdentity)
        db.Model.metadata.create_all(bind=db.engine, tables=[model.__table__ for model in models])
        store = db.session()
        now = datetime(2026, 12, 7, 2, tzinfo=UTC)
        store.add(NotificationChannel(id=1, name='Fixture', provider_key='fixture', enabled=False))
        store.add_all(
            NotificationDelivery(
                id=value,
                channel_id=1,
                event_key=f'fixture-{value}',
                event_type='fixture',
                domain='fixture',
                asset_type='fixture',
                asset_key='fixture',
                severity='info',
                status='sent',
                payload_json={},
                created_at=now,
            )
            for value in (1, 2, 3)
        )
        store.add(
            NotificationDeliveryIdentity(channel_id=1, event_key='fixture-1', source_delivery_id=1, first_seen_at=now)
        )
        store.commit()

        # Exercise real local writes and rollback without changing the PostgreSQL-only runtime guard.
        monkeypatch.setattr(identity_backfill, 'insert', sqlite_insert)
        repository = SimpleNamespace(
            get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name='postgresql')),
            new=store.new,
            dirty=store.dirty,
            deleted=store.deleted,
            query=store.query,
            execute=store.execute,
            commit=Mock(wraps=store.commit),
            rollback=store.rollback,
        )
        monkeypatch.setattr(identity_backfill, 'db', SimpleNamespace(session=repository))
        interruption = CancelledError('synthetic cancellation before page commit')

        def cancel_after_insert():
            assert NotificationDeliveryIdentity.query.count() == 3
            raise interruption

        def unusable_insert_result(statement):
            store.execute(statement)
            assert NotificationDeliveryIdentity.query.count() == 3
            return SimpleNamespace(rowcount=None)

        if failure == 'cancelled_commit':
            repository.commit.side_effect = cancel_after_insert
            with pytest.raises(CancelledError) as raised:
                reconcile_delivery_identity_batch(high_watermark=3, apply=True)
            assert raised.value is interruption
        else:
            repository.execute = unusable_insert_result
            with pytest.raises(TypeError):
                reconcile_delivery_identity_batch(high_watermark=3, apply=True)
            repository.commit.assert_not_called()

        assert not store.in_transaction()
        assert [row.source_delivery_id for row in NotificationDeliveryIdentity.query.all()] == [1]
        assert [row.status for row in NotificationDelivery.query.order_by(NotificationDelivery.id)] == ['sent'] * 3

        store.rollback()
        repository.execute = store.execute
        repository.commit.side_effect = None
        page = reconcile_delivery_identity_batch(high_watermark=3, apply=True)
        assert (page.last_scanned_id, page.already_present, page.inserted) == (3, 1, 2)
        assert NotificationDeliveryIdentity.query.count() == 3
