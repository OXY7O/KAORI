"""Only concrete Report storage write failures affect backend readiness."""

from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from boto3.exceptions import S3UploadFailedError
from botocore.exceptions import ClientError

from app.artifact_storage.base import ArtifactStorageInvalidKey
from app.reports.storage import service


@pytest.mark.parametrize(
    'error, is_storage_failure',
    [
        (OSError('storage unavailable'), True),
        (ClientError({'Error': {'Code': 'AccessDenied'}}, 'PutObject'), True),
        (S3UploadFailedError('upload failed'), True),
        (ArtifactStorageInvalidKey('outside scope'), False),
        (RuntimeError('unexpected implementation failure'), False),
    ],
)
def test_legacy_report_write_only_marks_io_or_provider_failure(monkeypatch, error, is_storage_failure):
    monkeypatch.setattr(service, 'runtime_selection', lambda _: SimpleNamespace(source='legacy'))
    monkeypatch.setattr(service, 'get_configured_storage_backend_name', lambda: 's3')
    backend = SimpleNamespace(save_file=Mock(side_effect=error))
    monkeypatch.setattr(service, 'get_active_report_storage_backend', lambda: backend)
    mark_unavailable = Mock()
    monkeypatch.setattr(service, 'mark_report_storage_backend_unavailable', mark_unavailable)

    source = Path('/synthetic/report.pdf')
    with pytest.raises(type(error)) as caught:
        unwrap(service.save_report_file)(source, 'test.pdf')

    assert caught.value is error
    backend.save_file.assert_called_once_with(source_path=source, object_key='test.pdf', content_type='application/pdf')
    if is_storage_failure:
        mark_unavailable.assert_called_once_with('s3', source='artifact_write_failure')
    else:
        mark_unavailable.assert_not_called()
