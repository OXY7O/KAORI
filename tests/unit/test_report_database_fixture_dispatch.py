"""Keep disposable storage fixtures on the real canonical admission path."""

import pytest
from celery import _state
from flask import Flask

from app.artifact_storage.archive_operations import require_archive_operations
from app.artifact_storage.report_operations import require_report_operations
from app.artifact_storage.runtime_lock import StorageRuntimeBusy, require_runtime_lock
from app.extensions.db import db
from app.platform_operations.data_lifecycle.storage_candidate import verify_candidate
from app.platform_operations.jobs.dispatcher import storage_job_dispatch_guard
from app.reports.storage.database_candidate import build_candidate_backend
from scripts.devcontainer.report_database_fixture_worker import configure_celery


@pytest.fixture
def storage_fixture_app(monkeypatch):
    monkeypatch.setattr(_state, 'default_app', None)
    monkeypatch.setattr(_state._tls, 'current_app', None, raising=False)
    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite://'
    db.init_app(app)
    configure_celery(app)
    return app


@pytest.mark.parametrize(
    ('job_type', 'scope', 'domains'),
    [
        ('report_storage', 's3-candidate', ('report',)),
        ('data_lifecycle', 'generated_report', ('report', 'archive')),
    ],
)
def test_disposable_fixture_applies_canonical_storage_fence(job_type, scope, domains, storage_fixture_app):
    with storage_fixture_app.app_context():
        with storage_job_dispatch_guard(job_type, scope):
            for domain in domains:
                require_runtime_lock(domain)
        for domain in domains:
            with pytest.raises(StorageRuntimeBusy, match='ownership is required'):
                require_runtime_lock(domain)


def test_disposable_worker_resolves_real_archive_candidate_verifier(storage_fixture_app):
    with storage_fixture_app.app_context():
        assert require_archive_operations().verify_candidate is verify_candidate


def test_disposable_worker_resolves_real_report_candidate_backend(storage_fixture_app):
    with storage_fixture_app.app_context():
        assert require_report_operations().build_candidate_backend is build_candidate_backend
