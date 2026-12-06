"""Verify exact Report operation wiring without provider I/O."""

import pytest
from flask import Flask

from app.artifact_storage.report_operations import REPORT_OPERATIONS_EXTENSION, require_report_operations
from app.bootstrap.storage_operations import register_storage_operations
from app.reports.storage import database_candidate, jobs, legacy_reader, local, openbao_credentials, s3, service, state


def test_report_operations_are_application_scoped_and_exact():
    app = Flask(__name__)
    register_storage_operations(app)
    with app.app_context():
        operations = require_report_operations()
        assert operations.get_shared_status is state.get_shared_report_storage_status
        assert operations.publish_shared_status is state.publish_shared_report_storage_status
        assert operations.require_published_status is state.require_published_report_storage_status
        assert operations.verify_backend is service.verify_report_storage_backend
        assert operations.build_candidate_backend is database_candidate.build_candidate_backend
        assert operations.retained_reader_digest is legacy_reader.retained_reader_digest
        assert operations.verify_retained_inventory is legacy_reader.verify_retained_inventory
        assert operations.build_legacy_backend is s3.build_s3_report_storage
        assert operations.resolve_runtime_credentials is openbao_credentials.resolve_runtime_credentials
        assert operations.local_root is local.report_local_root
    with Flask(__name__).app_context():
        with pytest.raises(RuntimeError, match='Report storage operations are not initialized'):
            require_report_operations()


def test_missing_or_invalid_report_operations_deny_admission():
    with pytest.raises(RuntimeError, match='Report storage operations are not initialized'):
        require_report_operations()
    app = Flask(__name__)
    with app.app_context():
        for value in (None, object()):
            app.extensions[REPORT_OPERATIONS_EXTENSION] = value
            with pytest.raises(RuntimeError, match='Report storage operations are not initialized'):
                require_report_operations()


@pytest.mark.parametrize(
    ('backend', 'options', 'expected'),
    [
        (
            's3',
            None,
            {'verify_candidate': False, 'local_path': None, 'historical_handling': {'mode': 'retain'}},
        ),
        (
            's3',
            jobs.ReportStorageRecoveryOptions(
                verify_candidate=True,
                retained_reader_revision='reader-revision',
                historical_handling={'mode': 'disconnect', 'fingerprint': 'reviewed-scope'},
            ),
            {
                'verify_candidate': True,
                'local_path': None,
                'historical_handling': {'mode': 'disconnect', 'fingerprint': 'reviewed-scope'},
                'retained_reader_revision': 'reader-revision',
            },
        ),
        (
            's3',
            jobs.ReportStorageRecoveryOptions(verify_candidate=True, configuration_only=True),
            {'configuration_only': True, 'local_path': None},
        ),
        (
            'local',
            jobs.ReportStorageRecoveryOptions(local_path='/managed/report', configuration_only=True),
            {'configuration_only': True, 'local_path': '/managed/report'},
        ),
    ],
)
def test_report_recovery_dispatch_preserves_worker_payload(monkeypatch, backend, options, expected):
    captured = {}

    def enqueue(**kwargs):
        captured.update(kwargs)
        return None, True

    monkeypatch.setattr(jobs, 'enqueue_canonical_job', enqueue)
    with Flask(__name__).app_context():
        result = jobs.enqueue_report_storage_recovery(
            revision='candidate',
            epoch=4,
            backend=backend,
            requested_by_user_id=17,
            auth_generation=3,
            options=options,
        )

    payload = {
        'revision': None if backend == 'local' else 'candidate',
        'epoch': 4,
        'backend': backend,
        'auth_generation': 3,
        **expected,
    }
    assert captured['payload'] == captured['parameters'] == payload
    assert captured['task'] is jobs.recover_report_storage_task
    assert captured['task_kwargs'] == {}
    assert captured['job_type'] == 'report_storage'
    assert captured['operation'] == 'recover_same_target'
    assert captured['queue_name'] == 'maintenance'
    assert captured['requested_by_user_id'] == 17
    assert captured['scope_key'] == 's3-recovery'
    assert captured['resource_group'] == 'report-storage:s3-recovery'
    assert captured['max_attempts'] == 1
    assert captured['dispatch_options'] == jobs.JobDispatchOptions(
        soft_time_limit_seconds=240,
        hard_time_limit_seconds=300,
        require_registered_worker=True,
    )
    assert result.created is True
    assert result.status == 'queued'
