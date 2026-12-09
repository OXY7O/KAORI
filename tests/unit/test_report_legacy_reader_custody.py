"""Separate original Report reader from the new S3 write destination (#5907)."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.artifact_storage import committed_adapter as adapter
from app.artifact_storage import database_cutover as cutover
from app.bootstrap.storage_operations import register_storage_operations
from app.reports.storage import legacy_reader


@pytest.fixture
def reader(monkeypatch):
    app = Flask(__name__)
    register_storage_operations(app)
    app.config.update(
        ARCHIVE_S3_ENDPOINT_URL='https://storage.example.invalid',
        ARCHIVE_S3_BUCKET='legacy',
        ARCHIVE_S3_PREFIX='archives',
    )
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    monkeypatch.setattr(legacy_reader, 'development_report_storage', lambda: True)
    monkeypatch.setattr(cutover, '_has_committed_runtime_authority', lambda _: False)
    session = Mock()
    session.execute.return_value.all.return_value = []
    monkeypatch.setattr(legacy_reader, 'db', SimpleNamespace(session=session))
    row = SimpleNamespace(
        revision='a' * 32,
        endpoint_url='https://storage.example.invalid',
        bucket='legacy',
        region='us-east-1',
        prefix='reports',
        force_path_style=True,
        approved_ca_bundle=None,
        retained_read_only=True,
    )
    row.approved_target_digest = cutover._profile_digest('report-retained-read-only-v1', row, 'system')
    row.verified_target_digest = row.approved_target_digest
    return app, row, session


def test_original_reader_role_denied_by_normal_candidate_and_writer(reader):
    app, row, _ = reader
    with app.app_context():
        assert legacy_reader.retained_reader_digest(row, require_verified=True) == row.approved_target_digest
        with pytest.raises(ValueError, match='writer authority'):
            cutover.candidate_qualification_digest('report', row)
        with pytest.raises(ValueError, match='writer authority'):
            cutover.custodied_generation_digest('report', row)
        with pytest.raises(ValueError, match='writer authority'):
            cutover.qualification_digest('report', row)
        assert cutover._reader_or_writer_digest('report', row, retained_reader=True) == row.approved_target_digest


@pytest.mark.parametrize('prefix', ['', 'reports', 'reports/other', 'report'])
def test_shared_original_bucket_requires_nonoverlapping_prefix(reader, prefix):
    app, row, _ = reader
    app.config['ARCHIVE_S3_PREFIX'] = prefix
    with app.app_context():
        if prefix == 'report':
            assert legacy_reader.retained_reader_digest(row, require_verified=True) == row.approved_target_digest
        else:
            with pytest.raises(ValueError, match='not independent'):
                legacy_reader.retained_reader_digest(row, require_verified=True)


def test_original_reader_rejects_unverified_or_changed_role(reader):
    app, row, _ = reader
    with app.app_context():
        row.verified_target_digest = None
        with pytest.raises(ValueError, match='evidence'):
            legacy_reader.retained_reader_digest(row, require_verified=True)
        row.verified_target_digest = row.approved_target_digest
        row.retained_read_only = False
        with pytest.raises(ValueError, match='role'):
            legacy_reader.retained_reader_digest(row, require_verified=True)


def test_original_reader_conflicts_with_admitted_archive_bucket(reader):
    app, row, session = reader
    session.execute.return_value.all.return_value = [(row.endpoint_url,)]
    with app.app_context(), pytest.raises(ValueError, match='admitted Archive'):
        legacy_reader.retained_reader_digest(row, require_verified=True)


def test_historical_adapter_never_allows_writable_flag(tmp_path, monkeypatch):
    load = Mock()
    monkeypatch.setattr(adapter, 'require_custodied_generation', load)
    with pytest.raises(ValueError, match='write or purge'):
        with adapter.open_committed_s3(
            'report',
            'a' * 32,
            cache_root=tmp_path,
            writable=True,
            retained_reader=True,
        ):
            pytest.fail('read-only generation granted writable access')
    load.assert_not_called()


def test_original_reader_rejects_writer_admitted_before_readback(reader):
    app, row, session = reader
    with app.app_context():
        profile = {'endpoint_url': row.endpoint_url, 'bucket': row.bucket}
        session.execute.return_value.all.return_value = []
        legacy_reader.require_original_reader_reservation(profile)
        session.execute.return_value.all.return_value = [(row.endpoint_url,)]
        with pytest.raises(ValueError, match='admitted Report writer'):
            legacy_reader.require_original_reader_reservation(profile)


def test_dev_verified_original_reader_ignores_unrelated_ambient_ca(reader, monkeypatch):
    app, row, _ = reader
    monkeypatch.setenv('AWS_CA_BUNDLE', '/unrelated/ca.pem')
    with app.app_context():
        assert legacy_reader.retained_reader_digest(row, require_verified=True) == row.approved_target_digest
        row.verified_target_digest = None
        with pytest.raises(ValueError, match='evidence'):
            legacy_reader.retained_reader_digest(row, require_verified=True)
