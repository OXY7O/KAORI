"""Local atomic inventory tests; do not call a Kubernetes provider."""

from asyncio import CancelledError
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.extensions.db import db
from app.kubernetes.inventory import synchronization as sync
from app.models.cluster import Cluster
from app.models.integration import IntegrationInstance
from app.models.kubernetes import KubernetesConnection


@pytest.mark.parametrize('outcome', ('staged', 'precommit', 'postcommit'))
def test_inventory_sync_releases_uncommitted_transaction_only(monkeypatch: pytest.MonkeyPatch, outcome: str) -> None:
    engine = create_engine('sqlite://')
    db.Model.metadata.tables['clusters'].create(engine)
    try:
        with Session(engine) as session:
            cluster = Cluster()
            cluster.id = 'fixture-cluster'
            cluster.name = 'Fixture cluster'
            cluster.environment = 'test'
            cluster.node_count = 1
            session.add(cluster)
            session.commit()

            instance = IntegrationInstance()
            instance.enabled = True
            instance.lifecycle_status = 'active'
            connection = KubernetesConnection()
            connection.cluster_id = 'fixture-cluster'
            connection.integration_instance = instance
            discover = Mock(return_value=object())
            rollback = Mock(wraps=session.rollback)
            monkeypatch.setattr(sync.db, 'session', session)
            monkeypatch.setattr(sync, '_discover_inventory', discover)
            monkeypatch.setattr(session, 'rollback', rollback)
            failure = (
                RuntimeError('synthetic completion callback failure') if outcome == 'postcommit' else CancelledError()
            )
            progress: list[int] = []

            def persisted_count() -> int | None:
                with Session(engine) as reader:
                    return reader.scalar(select(Cluster.node_count))

            def stage(*args) -> None:
                cluster.node_count = 2
                session.flush()
                assert session.scalar(select(Cluster.node_count)) == 2
                if outcome == 'staged':
                    raise failure

            def report(percent: int, _title: str, _message: str) -> None:
                progress.append(percent)
                if outcome == 'precommit' and percent == 98:
                    raise failure
                if percent == 100:
                    assert outcome == 'postcommit'
                    assert not session.in_transaction()
                    assert persisted_count() == 2
                    raise failure

            monkeypatch.setattr(sync, '_persist_inventory_resources', stage)
            with pytest.raises(type(failure)) as raised:
                sync.sync_inventory(cluster, connection, progress_callback=report)
            assert raised.value is failure
            assert not session.in_transaction()
            discover.assert_called_once_with(connection, report)
            if outcome == 'postcommit':
                rollback.assert_not_called()
                assert progress == [2, 98, 100]
                assert persisted_count() == 2
            else:
                rollback.assert_called_once_with()
                assert progress == ([2] if outcome == 'staged' else [2, 98])
                assert persisted_count() == 1
    finally:
        engine.dispose()
