"""Archive operations composition preserves existing owner and fails closed."""

from unittest.mock import Mock

import pytest
from flask import Flask

from app.artifact_storage.archive_operations import (
    ARCHIVE_OPERATIONS_EXTENSION,
    ArchiveStorageOperations,
    require_archive_operations,
)
from app.bootstrap.storage_operations import register_storage_operations
from app.platform_operations.data_lifecycle import storage_apply, storage_candidate


def test_archive_operations_are_application_scoped_and_exact():
    app = Flask(__name__)
    register_storage_operations(app)
    with app.app_context():
        operations = require_archive_operations()
        assert operations.verify_candidate is storage_candidate.verify_candidate
        assert operations.verify_synthetic_backend is storage_candidate.verify_archive_synthetic_backend
        assert operations.require_apply_job is storage_apply.require_apply_job
        assert operations.apply_storage_configuration is storage_apply.apply_storage_configuration
    with Flask(__name__).app_context():
        with pytest.raises(RuntimeError, match='Archive storage operations are not initialized'):
            require_archive_operations()


def test_missing_or_invalid_archive_operations_deny_admission():
    with pytest.raises(RuntimeError, match='Archive storage operations are not initialized'):
        require_archive_operations()
    app = Flask(__name__)
    with app.app_context():
        for value in (None, object(), ArchiveStorageOperations(Mock(), Mock(), Mock(), None)):
            app.extensions[ARCHIVE_OPERATIONS_EXTENSION] = value
            with pytest.raises(RuntimeError, match='Archive storage operations are not initialized'):
                require_archive_operations()
