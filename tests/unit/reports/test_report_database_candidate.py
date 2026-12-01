"""Report candidate configuration and credential boundary (#5532)."""

import pytest

from app.reports.storage.database_candidate import _profile


def _values() -> dict[str, str]:
    return {
        'endpoint_url': 'https://s3.example.invalid', 'bucket': 'kaori-reports',
        'region': 'us-east-1', 'prefix': 'reports', 'force_path_style': 'true',
    }


def test_profile_accepts_https_and_path_style() -> None:
    assert _profile(_values())['force_path_style'] is True


@pytest.mark.parametrize('endpoint', [
    'http://s3.example.invalid', 'https://user:secret@s3.example.invalid',
    'https://s3.example.invalid/path', 'https://s3.example.invalid?token=x',
])
def test_profile_rejects_insecure_or_embedded_credentials(endpoint: str) -> None:
    with pytest.raises(ValueError):
        _profile({**_values(), 'endpoint_url': endpoint})


def test_profile_rejects_prefix_traversal() -> None:
    with pytest.raises(ValueError):
        _profile({**_values(), 'prefix': '../other'})


def test_target_requires_exact_deployment_approval() -> None:
    from flask import Flask

    from app.reports.storage.database_candidate import _target_approved

    app = Flask(__name__)
    app.config.update(REPORT_S3_ENDPOINT_URL='https://s3.example.invalid', REPORT_S3_BUCKET='kaori-reports')
    with app.app_context():
        assert _target_approved('https://s3.example.invalid/', 'kaori-reports')
        assert not _target_approved('https://other.example.invalid', 'kaori-reports')
        assert not _target_approved('https://s3.example.invalid', 'another-bucket')


def test_both_key_fields_use_existing_encrypted_type() -> None:
    from app.models.report import ReportStorageCandidate
    from app.security.credentials import EncryptedText

    for field in ('access_key_id', 'secret_access_key'):
        assert isinstance(ReportStorageCandidate.__table__.c[field].type, EncryptedText)
