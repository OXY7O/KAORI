"""Local transaction regression for interruptions before inventory durability."""

from asyncio import CancelledError
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from flask import Flask
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.extensions.db import db
from app.integrations.storage.object_storage.providers.minio.client import MinioBucketSummary
from app.models.integration import IntegrationInstance
from app.models.minio import MinioInstance
from app.models.object_storage import ObjectStorageBucket, ObjectStorageSystem
from app.storage.object_storage.inventory import sync


@pytest.mark.parametrize('interrupt_at', ('discovery', 'commit'))
def test_interrupted_inventory_preserves_committed_buckets_and_lineage(
    monkeypatch: pytest.MonkeyPatch, interrupt_at: str
) -> None:
    previous_observed_at = datetime(2026, 10, 1, tzinfo=UTC)
    interruption = CancelledError('synthetic inventory interruption')
    engine = create_engine('sqlite://')
    metadata = db.Model.metadata
    metadata.create_all(
        engine,
        tables=[
            metadata.tables[name]
            for name in ('integration_instances', 'object_storage_systems', 'object_storage_buckets')
        ],
    )
    try:
        with Session(engine) as session, Flask(__name__).app_context():
            canonical = IntegrationInstance()
            canonical.id = 7
            canonical.name = 'Fixture'
            canonical.integration_type = 'object_storage'
            canonical.provider_key = 'minio'
            canonical.adapter_key = 's3'
            canonical.readiness_status = 'ready'
            canonical.metadata_json = {
                'object_storage_connection_generation': 3,
                'object_storage_inventory_generation': 2,
            }
            system = ObjectStorageSystem()
            system.id = 'storage-fixture'
            system.name = 'Fixture'
            system.environment = 'test'
            system.inventory_observed_at = previous_observed_at
            previous = ObjectStorageBucket()
            previous.name = 'previous'
            previous.object_storage_system_id = system.id
            previous.observed_at = previous_observed_at
            session.add_all([canonical, system, previous])
            session.commit()
            instance = MinioInstance()
            instance.integration_instance = canonical
            instance.object_storage_system = system
            real_refresh = session.refresh

            def refresh(value, **kwargs) -> None:
                if value is not instance:
                    real_refresh(value, **kwargs)

            def discover(*_args, **_kwargs):
                assert session.in_transaction()
                if interrupt_at == 'discovery':
                    raise interruption
                return SimpleNamespace(
                    buckets=(MinioBucketSummary(name='new', creation_date=None),),
                    warning_count=0,
                    latency_ms=3,
                    usage_stats_mode='disabled',
                )

            def interrupt_commit() -> None:
                session.flush()
                assert session.scalars(select(ObjectStorageBucket.name)).all() == ['new']
                lineage = canonical.metadata_json
                assert lineage is not None and lineage['object_storage_inventory_generation'] == 3
                raise interruption

            monkeypatch.setattr(sync, 'db', SimpleNamespace(session=session))
            monkeypatch.setattr(session, 'refresh', refresh)
            monkeypatch.setattr(session, 'commit', interrupt_commit)
            monkeypatch.setattr(sync, 'collect_instance_bucket_inventory', discover)
            with pytest.raises(CancelledError) as raised:
                sync.sync_object_storage_inventory(instance)
            assert raised.value is interruption
            assert not session.in_transaction()
            assert session.scalars(select(ObjectStorageBucket.name)).all() == ['previous']
            lineage = canonical.metadata_json
            assert lineage is not None and lineage['object_storage_inventory_generation'] == 2
            assert system.inventory_observed_at == previous_observed_at.replace(tzinfo=None)
    finally:
        engine.dispose()
