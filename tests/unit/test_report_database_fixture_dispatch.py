"""Keep disposable storage fixtures on the real canonical admission path."""

import pytest
from celery import _state
from flask import Flask

from app.artifact_storage.runtime_lock import StorageRuntimeBusy, require_runtime_lock
from app.extensions.db import db
from app.platform_operations.jobs.dispatcher import storage_job_dispatch_guard
from scripts.devcontainer.report_database_fixture_worker import configure_celery


@pytest.mark.parametrize(
    ('job_type', 'scope', 'domains'),
    [
        ('report_storage', 's3-candidate', ('report',)),
        ('data_lifecycle', 'generated_report', ('report', 'archive')),
    ],
)
def test_disposable_fixture_applies_canonical_storage_fence(job_type, scope, domains, monkeypatch):
    monkeypatch.setattr(_state, 'default_app', None)
    monkeypatch.setattr(_state._tls, 'current_app', None, raising=False)
    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    db.init_app(app)
    configure_celery(app)

    with app.app_context():
        with storage_job_dispatch_guard(job_type, scope):
            for domain in domains:
                require_runtime_lock(domain)
        for domain in domains:
            with pytest.raises(StorageRuntimeBusy, match='ownership is required'):
                require_runtime_lock(domain)
