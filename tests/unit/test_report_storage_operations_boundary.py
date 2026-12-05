"""Verify exact Report operation wiring without provider I/O."""

import pytest
from flask import Flask

from app.artifact_storage.report_operations import REPORT_OPERATIONS_EXTENSION, require_report_operations
from app.bootstrap.storage_operations import register_storage_operations
from app.reports.storage import database_candidate, legacy_reader, local, openbao_credentials, s3, service, state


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
