"""Real PostgreSQL synthetic-generation status lock qualification only."""

import base64
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from threading import Event

from flask import current_app
from sqlalchemy import select, text, update

from app.extensions.db import db
from app.models.integration import IntegrationInstance
from app.models.secrets_pki import SecretInventoryCollectionState
from scripts.devcontainer.managed_ssh_metadata_status import SCHEMA, status


def qualify_lock(issuer, issuer_raw, receipt, permit):
    assert os.getenv('KAORI_SYNTHETIC_MANAGED_SSH_METADATA_LOCK_FIXTURE') == '1' and os.geteuid() == 0
    engine = db.engine
    app = current_app._get_current_object()
    assert engine.dialect.name == 'postgresql'
    with engine.connect() as connection:
        assert connection.scalar(text('SELECT current_database()')) == 'kaori_fixture'
    request = dict(
        schema=SCHEMA,
        project=issuer.project,
        source=issuer.source_sha,
        issuer_install=base64.b64encode(issuer_raw).decode('ascii'),
        receipt=asdict(receipt),
        permit=base64.b64encode(permit.raw).decode('ascii'),
        identity_pin=permit.identity_pin,
    )
    original = status(request, now=datetime.now(UTC))
    assert original['due'] is False
    started = Event()
    worker_pid = []

    def worker():
        with app.app_context():
            worker_pid.append(db.session.scalar(text('SELECT pg_backend_pid()')))
            started.set()
            return status(request, now=datetime.now(UTC))

    state = SecretInventoryCollectionState
    scope = (
        state.integration_instance_id == issuer.issuer_instance_id,
        state.provider_namespace == '',
        state.mount == 'kaori-automation',
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with engine.begin() as connection:
            connection.execute(
                select(IntegrationInstance.id)
                .where(IntegrationInstance.id == issuer.issuer_instance_id)
                .with_for_update()
            ).scalar_one()
            work = pool.submit(worker)
            assert started.wait(timeout=10)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if connection.scalar(text('SELECT cardinality(pg_blocking_pids(:pid))'), {'pid': worker_pid[0]}) > 0:
                    break
                assert not work.done(), 'Status must wait for canonical collector commit'
                time.sleep(0.05)
            else:
                raise AssertionError('No observed canonical provider lock wait')
            connection.execute(update(state).where(*scope).values(status='stale'))
        changed = work.result(timeout=20)
        assert changed['due'] is True and changed['generation'] != original['generation']
    with engine.begin() as connection:
        connection.execute(
            select(IntegrationInstance.id).where(IntegrationInstance.id == issuer.issuer_instance_id).with_for_update()
        ).scalar_one()
        connection.execute(update(state).where(*scope).values(status='ready'))
    assert status(request, now=datetime.now(UTC)) == original
    print(
        'MANAGED_METADATA_STATUS_SERIALIZATION=PASS; real PostgreSQL lock wait and committed generation, rollback-only status',
        flush=True,
    )
