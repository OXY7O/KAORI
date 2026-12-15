"""Exercise the existing canonical row writer inside a disposable transaction."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import create_app
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.verification_target import canonical_pilot_target
from app.kubernetes.cluster import service
from app.models.cluster import Cluster
from app.models.integration import IntegrationBinding, IntegrationInstance
from app.models.kubernetes import KubernetesConnection


@pytest.mark.parametrize('persist', [False, True])
def test_registration_row_visibility_is_atomic(persist):
    if os.getenv('KAORI_QA_POSTGRES_RUNTIME_ADMISSION') != '1':
        pytest.skip('Requires disposable PostgreSQL runtime admission fixture')
    with create_app('testing').app_context():
        assert db.engine.dialect.name == 'postgresql'
        assert db.engine.url.host == '127.0.0.1'
        transaction = db.session.begin()
        cluster = service._stage_cluster_registration(
            name=f'qa-{uuid4()}',
            environment='laboratory',
            kubeconfig='clusters: [{cluster: {server: "https://kubespray-registration.invalid:6443"}}]',
        )
        db.session.flush()
        connection = cluster.kubernetes_connection
        assert connection is not None
        assert connection.verify_ssl is True and connection.allow_weak_tls is False
        cluster_id, connection_id = cluster.id, connection.id
        instance_id = connection.integration_instance_id
        binding_id = db.session.scalar(
            select(IntegrationBinding.id).where(IntegrationBinding.integration_instance_id == instance_id)
        )
        assert binding_id is not None
        target = (connection_id, instance_id, binding_id)
        assert canonical_pilot_target(connection, cluster_id=cluster_id) == target

        def observe(session):
            return (
                session.get(Cluster, cluster_id),
                session.get(KubernetesConnection, connection_id),
                session.get(IntegrationInstance, instance_id),
                session.get(IntegrationBinding, binding_id),
            )

        with Session(db.engine) as outsider:
            assert observe(outsider) == (None, None, None, None)
        if persist:
            transaction.commit()
        else:
            transaction.rollback()
        with Session(db.engine) as outsider:
            observed = observe(outsider)
            if persist:
                assert all(row is not None for row in observed)
                assert canonical_pilot_target(observed[1], cluster_id=cluster_id) == target
                assert observed[1].readiness_status is None
            else:
                assert observed == (None, None, None, None)


def test_manual_registration_preserves_commit_and_duplicate_rejection():
    if os.getenv('KAORI_QA_POSTGRES_RUNTIME_ADMISSION') != '1':
        pytest.skip('Requires disposable PostgreSQL runtime admission fixture')
    with create_app('testing').app_context():
        assert db.engine.dialect.name == 'postgresql'
        assert db.engine.url.host == '127.0.0.1'
        name = f'qa-{uuid4()}'
        config = 'clusters: [{cluster: {server: "https://manual-registration.invalid:6443"}}]'
        cluster = service.create_cluster(name, 'laboratory', config, description='QA fixture')
        with Session(db.engine) as observer:
            existing = observer.get(Cluster, cluster.id)
            assert existing is not None and existing.description == 'QA fixture'
            assert canonical_pilot_target(existing.kubernetes_connection, cluster_id=existing.id) is not None
        with pytest.raises(ValueError, match='Cluster name already exists'):
            service.create_cluster(name, 'laboratory', config)
