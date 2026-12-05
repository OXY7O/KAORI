from pathlib import Path

import pytest
from flask import Flask

from app.reports.storage.service import build_report_storage_backend, get_configured_storage_backend_name


def test_unsupported_backend_never_resolves_to_local():
    app = Flask(__name__)
    with app.app_context():
        app.config['REPORT_STORAGE_BACKEND'] = 'S3-typo'
        assert get_configured_storage_backend_name() == 's3-typo'
        with pytest.raises(RuntimeError, match='Unsupported report storage backend'):
            build_report_storage_backend(get_configured_storage_backend_name())
        app.config['REPORT_STORAGE_BACKEND'] = None
        assert get_configured_storage_backend_name() == 'local'


def test_unknown_backend_does_not_project_local_target():
    root = Path(__file__).resolve().parents[3]

    template = (root / 'app/templates/reports/storage/index.html').read_text()

    service = (root / 'app/reports/storage/service.py').read_text()

    assert "payload.active_backend == 's3' and payload.s3" in template
    assert "elif payload.active_backend == 'local' and payload.local" in template

    assert (
        'Active destination unavailable. Publication remains paused until storage authority is qualified.'
    ) in template

    assert "backend_status.get('state') == 'unsupported'" in service
    assert 'All new artifact writes remain paused.' in service
