from pathlib import Path

import pytest
from flask import Flask

from app.reports.storage import service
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


def test_unknown_backend_does_not_project_local_target(monkeypatch):
    root = Path(__file__).resolve().parents[3]

    template = (root / 'app/templates/reports/storage/index.html').read_text()

    assert "payload.active_backend == 's3' and payload.s3" in template
    assert "elif payload.active_backend == 'local' and payload.local" in template

    assert (
        'Active destination unavailable. Publication remains paused until storage authority is qualified.'
    ) in template

    app = Flask(__name__)
    monkeypatch.setattr(service, 'runtime_status_selection', lambda _domain: None)
    monkeypatch.setattr(service, 'get_storage_config_fingerprint', lambda _backend: 'synthetic')
    monkeypatch.setattr(service, '_cache_storage_status', lambda _backend, status, **_kwargs: status)

    with app.app_context():
        status = service.get_report_storage_backend_status('s3-typo', force=True)

    assert status['backend'] == 's3-typo'
    assert status['state'] == 'unsupported'
    assert status['available'] is False
    assert status['read_available'] is False
    assert status['write_available'] is False

    posture = service.build_storage_operations_posture(
        backend_name='s3-typo',
        backend_status=status,
        artifact_summary={},
        readiness_monitor={},
    )
    assert posture['title'] == 'Unsupported Artifact Storage Backend'
    assert posture['write_label'] == 'Paused'
    assert 'All new artifact writes remain paused.' in posture['description']
