"""Source-level exact target and revision boundary."""

from types import SimpleNamespace

import pytest
from flask import Flask

from app.artifact_storage.database_cutover import qualification_digest, resolve_database_pair


def test_report_digest_binds_revision_and_full_destination(monkeypatch) -> None:
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    app = Flask(__name__)
    app.config.update(
        REPORT_S3_ENDPOINT_URL='https://s3.example.invalid', REPORT_S3_BUCKET='reports',
        REPORT_S3_REGION='us-east-1', REPORT_S3_PREFIX='reports', REPORT_S3_FORCE_PATH_STYLE=True,
    )
    row = SimpleNamespace(
        revision='a' * 32, endpoint_url='https://s3.example.invalid', bucket='reports',
        region='us-east-1', prefix='reports', force_path_style=True,
    )
    with app.app_context():
        first = qualification_digest('report', row)
        row.revision = 'b' * 32
        assert qualification_digest('report', row) != first
        row.prefix = 'another'
        with pytest.raises(ValueError, match='differs'):
            qualification_digest('report', row)


def test_database_source_rejects_mixed_env_without_db_access(monkeypatch) -> None:
    app = Flask(__name__)
    app.config.update(REPORT_S3_CREDENTIAL_SOURCE='database', REPORT_S3_ACCESS_KEY_ID='synthetic')
    with app.app_context(), pytest.raises(RuntimeError, match='unqualified'):
        resolve_database_pair('report')


def test_database_read_rejects_native_overlay(monkeypatch) -> None:
    app = Flask(__name__)
    app.config.update(REPORT_S3_CREDENTIAL_SOURCE='database')
    monkeypatch.setenv('KAORI_ARCHIVE_NATIVE_ACTIVE', 'true')
    with app.app_context(), pytest.raises(RuntimeError, match='unqualified'):
        resolve_database_pair('report')
