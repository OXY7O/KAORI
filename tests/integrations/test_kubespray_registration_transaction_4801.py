"""Exercise the existing canonical row writer inside a disposable transaction."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import create_app
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.verification_target import canonical_pilot_target
from app.kubernetes.cluster.service import _sync_kubernetes_runtime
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
        cluster = Cluster(name=f'qa-{uuid4()}', environment='laboratory')
        db.session.add(cluster)
        db.session.flush()
        connection = _sync_kubernetes_runtime(
            cluster,
            kubeconfig='synthetic-test-data-not-a-kubeconfig',
            server='https://kubespray-registration.invalid:6443',
            verify_ssl=True,
            allow_weak_tls=False,
        )
        db.session.flush()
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
