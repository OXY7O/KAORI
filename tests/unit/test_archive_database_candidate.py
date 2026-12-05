"""Independent Archive candidate configuration boundaries (#5609)."""

from unittest.mock import Mock

import pytest
from flask import Flask

from app.artifact_storage import database_cutover, service
from app.models.archive import ArchiveStorageCandidate
from app.security.credentials import EncryptedText


def test_no_report_default_or_shared_target(monkeypatch) -> None:
    from types import SimpleNamespace

    app = Flask(__name__)
    endpoint = 'https://s3.example.invalid'

    app.config.update(
        REPORT_S3_ENDPOINT_URL=endpoint,
        REPORT_S3_BUCKET='reports',
    )

    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)

    destination = {
        'ENDPOINT_URL': endpoint,
        'BUCKET': 'archives',
        'REGION': 'us-east-1',
        'PREFIX': 'archives',
        'FORCE_PATH_STYLE': True,
    }

    for suffix in destination:
        monkeypatch.delenv(f'ARCHIVE_S3_{suffix}', raising=False)

    row = SimpleNamespace(
        revision='a' * 32,
        endpoint_url=endpoint,
        bucket='archives',
        region='us-east-1',
        prefix='archives',
        force_path_style=True,
    )

    with app.app_context():
        # Report configuration cannot authorize Archive.
        with pytest.raises(ValueError):
            database_cutover.qualification_digest('archive', row)

        # Process declarations alone do not qualify the application target.
        for suffix, value in destination.items():
            monkeypatch.setenv(
                f'ARCHIVE_S3_{suffix}',
                'true' if value is True else str(value),
            )

        with pytest.raises(ValueError):
            database_cutover.qualification_digest('archive', row)

        # Both process and application declarations must agree.
        app.config.update({f'ARCHIVE_S3_{suffix}': value for suffix, value in destination.items()})

        digest = database_cutover.qualification_digest('archive', row)
        assert len(digest) == 64

        # A shared Report/Archive destination remains forbidden.
        app.config['ARCHIVE_S3_BUCKET'] = 'reports'
        monkeypatch.setenv('ARCHIVE_S3_BUCKET', 'reports')
        row.bucket = 'reports'

        with pytest.raises(ValueError, match='independent'):
            database_cutover.qualification_digest('archive', row)

        # Restore the independently admitted bucket.
        app.config['ARCHIVE_S3_BUCKET'] = 'archives'
        monkeypatch.setenv('ARCHIVE_S3_BUCKET', 'archives')
        row.bucket = 'archives'

        assert database_cutover.qualification_digest('archive', row) == digest

        # Endpoint drift must not reuse the existing qualification.
        row.endpoint_url = 'https://other.example.invalid'

        with pytest.raises(ValueError, match='endpoint'):
            database_cutover.qualification_digest('archive', row)


def test_archive_pair_uses_existing_encryption() -> None:
    for field in ('access_key_id', 'secret_access_key'):
        assert isinstance(ArchiveStorageCandidate.__table__.c[field].type, EncryptedText)


def test_candidate_form_is_write_only_and_shared() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    shared = ' '.join((root / 'app/templates/components/storage_candidate_form.html').read_text().split())
    assert ('type="password" {% if candidate_editable %}name="access_key_id" required{% endif %}') in shared
    assert ('type="password" {% if candidate_editable %}name="secret_access_key" required{% endif %}') in shared
    assert 'database_candidate.access_key_id' not in shared
    assert 'database_candidate.secret_access_key' not in shared
    for relative in (
        'app/templates/reports/storage/_database_candidate.html',
        'app/templates/platform_operations/data_lifecycle/partials/_storage_candidate.html',
    ):
        assert 'components/storage_candidate_form.html' in (root / relative).read_text()


@pytest.fixture
def archive_database_app(tmp_path, monkeypatch):
    app = Flask(__name__, instance_path=str(tmp_path))
    for suffix, value in (('CREDENTIAL_SOURCE', 'database'), ('DATABASE_REVISION', 'a' * 32)):
        key = f'ARCHIVE_S3_{suffix}'
        monkeypatch.setenv(key, value)
        app.config[key] = value
    app.config.update(
        ARCHIVE_STORAGE_BACKEND='s3',
        ARCHIVE_S3_BUCKET='synthetic-archive',
        ARCHIVE_S3_REGION='us-east-1',
        ARCHIVE_S3_ENDPOINT_URL='https://archive.example.invalid',
        ARCHIVE_S3_PREFIX='archives',
        ARCHIVE_S3_FORCE_PATH_STYLE=True,
    )
    return app


_LOCATOR_FIELDS = (
    'profile_name',
    'backend',
    's3_bucket',
    's3_region',
    's3_endpoint_url',
    's3_prefix',
    's3_force_path_style',
)


@pytest.mark.parametrize('missing', _LOCATOR_FIELDS)
def test_database_historical_locator_requires_all_fields(archive_database_app, monkeypatch, missing) -> None:
    resolver = Mock(side_effect=AssertionError('credential resolution before locator qualification'))
    backend = Mock()
    monkeypatch.setattr(database_cutover, 'resolve_database_pair', resolver)
    monkeypatch.setattr(service, 'S3ArtifactStorage', backend)
    with archive_database_app.app_context():
        locator = service.build_storage_locator('archive')
        locator.pop(missing)
        with pytest.raises(RuntimeError, match='independent qualification'):
            service.build_artifact_storage_for_backend('archive', 's3', locator=locator)
    resolver.assert_not_called()
    backend.assert_not_called()


@pytest.mark.parametrize(
    'key,value',
    [
        ('profile_name', 'report'),
        ('backend', 'local'),
        ('s3_bucket', 'other'),
        ('s3_region', 'eu-west-1'),
        ('s3_endpoint_url', 'https://other.example.invalid'),
        ('s3_prefix', 'other'),
        ('s3_force_path_style', False),
        ('s3_force_path_style', 1),
        ('s3_force_path_style', 'true'),
        ('s3_force_path_style', None),
    ],
)
def test_database_historical_locator_denies_drift(archive_database_app, monkeypatch, key, value) -> None:
    resolver = Mock(side_effect=AssertionError('credential resolution before locator qualification'))
    backend = Mock()
    monkeypatch.setattr(database_cutover, 'resolve_database_pair', resolver)
    monkeypatch.setattr(service, 'S3ArtifactStorage', backend)
    with archive_database_app.app_context():
        locator = service.build_storage_locator('archive')
        locator[key] = value
        with pytest.raises(RuntimeError, match='independent qualification'):
            service.build_artifact_storage_for_backend('archive', 's3', locator=locator)
    resolver.assert_not_called()
    backend.assert_not_called()


@pytest.mark.parametrize('historical', [False, True])
def test_database_archive_accepts_exact_destination(archive_database_app, monkeypatch, historical) -> None:
    resolver = Mock(return_value=('synthetic-access', 'synthetic-secret'))
    backend = Mock()
    monkeypatch.setattr(database_cutover, 'resolve_database_pair', resolver)
    monkeypatch.setattr(service, 'S3ArtifactStorage', backend)
    with archive_database_app.app_context():
        locator = service.build_storage_locator('archive') if historical else None
        service.build_artifact_storage_for_backend('archive', 's3', locator=locator)
    resolver.assert_called_once_with('archive')
    backend.assert_called_once()
    assert backend.call_args.kwargs['bucket'] == 'synthetic-archive'
    assert backend.call_args.kwargs['force_path_style'] is True
