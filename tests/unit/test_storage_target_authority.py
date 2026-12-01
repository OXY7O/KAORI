"""Committed candidate authority remains separate from active runtime selection."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.artifact_storage import database_cutover as cutover


@pytest.fixture
def bound_candidate(monkeypatch):
    app = Flask(__name__)
    for domain in ('REPORT', 'ARCHIVE'):
        for suffix in ('ENDPOINT_URL', 'BUCKET', 'REGION', 'PREFIX', 'FORCE_PATH_STYLE', 'CA_BUNDLE'):
            monkeypatch.delenv(f'{domain}_S3_{suffix}', raising=False)
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    row = SimpleNamespace(
        revision='a' * 32, endpoint_url='https://storage.example.invalid',
        bucket='report-bucket', region='us-east-1', prefix='reports',
        force_path_style=True, approved_target_digest=None, verified_target_digest=None,
    )
    session = Mock()
    session.execute.return_value.all.return_value = []
    monkeypatch.setattr(cutover, 'db', SimpleNamespace(session=session, engine=SimpleNamespace(
        dialect=SimpleNamespace(name='postgresql'),
    )))
    monkeypatch.setattr(cutover, 'latest_candidate', Mock(return_value=row))
    return app, row, session


def test_commit_exact_destination_then_verify_without_destination_env(bound_candidate):
    app, row, session = bound_candidate
    app.config.update(
        REPORT_S3_ENDPOINT_URL=row.endpoint_url, REPORT_S3_BUCKET=row.bucket,
        REPORT_S3_REGION=row.region, REPORT_S3_PREFIX=row.prefix, REPORT_S3_FORCE_PATH_STYLE=True,
    )
    with app.app_context():
        assert cutover.stage_candidate_target('report', row.revision) is True
        assert row.approved_target_digest is not None
        assert row.verified_target_digest is None
        assert cutover.stage_candidate_target('report', row.revision) is False
        for key in ('ENDPOINT_URL', 'BUCKET', 'REGION', 'PREFIX', 'FORCE_PATH_STYLE'):
            app.config.pop(f'REPORT_S3_{key}')
        assert cutover.candidate_qualification_digest('report', row) == row.approved_target_digest
        with pytest.raises(ValueError):
            cutover.qualification_digest('report', row)
    session.commit.assert_not_called()


@pytest.mark.parametrize('change', ['revision', 'endpoint_url', 'bucket', 'region', 'prefix', 'force_path_style'])
def test_bound_authority_rejects_changed_generation(bound_candidate, change):
    app, row, _ = bound_candidate
    with app.app_context():
        row.approved_target_digest = cutover._profile_digest('report', row, 'system')
        setattr(row, change, False if change == 'force_path_style' else 'changed')
        with pytest.raises(ValueError, match='differs'):
            cutover.candidate_qualification_digest('report', row)


def test_bound_authority_rejects_peer_and_legacy_conflicts(bound_candidate):
    app, row, session = bound_candidate
    with app.app_context():
        row.approved_target_digest = cutover._profile_digest('report', row, 'system')
        session.execute.return_value.all.return_value = [(row.endpoint_url, row.bucket)]
        with pytest.raises(ValueError, match='independent'):
            cutover.candidate_qualification_digest('report', row)
        session.execute.return_value.all.return_value = []
        app.config['REPORT_S3_ENDPOINT_URL'] = 'https://different.example.invalid'
        with pytest.raises(ValueError):
            cutover.candidate_qualification_digest('report', row)


def test_unbound_candidate_cannot_grant_new_destination(bound_candidate):
    app, row, _ = bound_candidate
    with app.app_context(), pytest.raises(ValueError):
        cutover.stage_candidate_target('report', row.revision)
    assert row.approved_target_digest is None


def test_bound_archive_survives_removal_of_independent_target_declarations(bound_candidate, monkeypatch):
    app, row, _ = bound_candidate
    row.bucket = 'archive-bucket'
    row.prefix = 'archives'
    fields = {
        'ENDPOINT_URL': row.endpoint_url, 'BUCKET': row.bucket,
        'REGION': row.region, 'PREFIX': row.prefix, 'FORCE_PATH_STYLE': True,
    }
    for key, value in fields.items():
        name = f'ARCHIVE_S3_{key}'
        app.config[name] = value
        monkeypatch.setenv(name, 'true' if value is True else value)
    with app.app_context():
        assert cutover.stage_candidate_target('archive', row.revision)
        for key in fields:
            name = f'ARCHIVE_S3_{key}'
            app.config.pop(name)
            monkeypatch.delenv(name)
        assert cutover.candidate_qualification_digest('archive', row) == row.approved_target_digest
        with pytest.raises(ValueError):
            cutover.qualification_digest('archive', row)
        monkeypatch.setenv('ARCHIVE_S3_PREFIX', row.prefix)
        with pytest.raises(ValueError):
            cutover.candidate_qualification_digest('archive', row)


def test_committed_target_does_not_fall_back_from_custom_ca(bound_candidate, tmp_path):
    app, row, _ = bound_candidate
    ca = tmp_path / 'test-ca.pem'
    ca.write_bytes(b'synthetic CA identity only')
    app.config['REPORT_S3_CA_BUNDLE'] = str(ca)
    with app.app_context():
        row.approved_target_digest = cutover._profile_digest('report', row, cutover.storage_trust_identity('report'))
        assert cutover.candidate_qualification_digest('report', row) == row.approved_target_digest
        ca.write_bytes(b'changed CA identity')
        with pytest.raises(ValueError, match='differs'):
            cutover.candidate_qualification_digest('report', row)
        app.config.pop('REPORT_S3_CA_BUNDLE')
        with pytest.raises(ValueError, match='differs'):
            cutover.candidate_qualification_digest('report', row)


def test_unbound_legacy_cannot_reuse_peer_committed_destination(bound_candidate):
    app, row, session = bound_candidate
    app.config.update(
        REPORT_S3_ENDPOINT_URL=row.endpoint_url, REPORT_S3_BUCKET=row.bucket,
        REPORT_S3_REGION=row.region, REPORT_S3_PREFIX=row.prefix, REPORT_S3_FORCE_PATH_STYLE=True,
    )
    session.execute.return_value.all.return_value = [(row.endpoint_url, row.bucket)]
    with app.app_context(), pytest.raises(ValueError, match='independent'):
        cutover.candidate_qualification_digest('report', row)
