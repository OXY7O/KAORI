"""Source-level exact target and revision boundary."""

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from flask import Flask

from app.artifact_storage import database_cutover
from app.artifact_storage.database_cutover import qualification_digest, resolve_database_pair


def test_report_digest_binds_revision_and_full_destination(monkeypatch) -> None:
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    app = Flask(__name__)
    app.config.update(
        REPORT_S3_ENDPOINT_URL='https://s3.example.invalid',
        REPORT_S3_BUCKET='reports',
        REPORT_S3_REGION='us-east-1',
        REPORT_S3_PREFIX='reports',
        REPORT_S3_FORCE_PATH_STYLE=True,
    )
    row = SimpleNamespace(
        revision='a' * 32,
        endpoint_url='https://s3.example.invalid',
        bucket='reports',
        region='us-east-1',
        prefix='reports',
        force_path_style=True,
    )
    with app.app_context():
        first = qualification_digest('report', row)
        previous_digest = hashlib.sha256(
            json.dumps(
                [
                    'report',
                    row.revision,
                    row.endpoint_url,
                    row.bucket,
                    row.region,
                    row.prefix,
                    row.force_path_style,
                    'system',
                ],
                separators=(',', ':'),
            ).encode()
        ).hexdigest()
        assert first != previous_digest
        row.revision = 'b' * 32
        assert qualification_digest('report', row) != first
        row.prefix = 'another'
        with pytest.raises(ValueError, match='differs'):
            qualification_digest('report', row)


@pytest.fixture
def database_selection(monkeypatch):
    def configure(domain: str) -> Flask:
        app = Flask(__name__)
        for name in ('REPORT', 'ARCHIVE'):
            for suffix in ('CREDENTIAL_SOURCE', 'DATABASE_REVISION', 'ACCESS_KEY_ID', 'SECRET_ACCESS_KEY'):
                monkeypatch.delenv(f'{name}_S3_{suffix}', raising=False)
            for mode in ('ACTIVE', 'CANDIDATE'):
                monkeypatch.delenv(f'KAORI_{name}_NATIVE_{mode}', raising=False)
        prefix = domain.upper()
        for suffix, value in (('CREDENTIAL_SOURCE', 'database'), ('DATABASE_REVISION', 'a' * 32)):
            key = f'{prefix}_S3_{suffix}'
            monkeypatch.setenv(key, value)
            app.config[key] = value
        return app

    return configure


@pytest.mark.parametrize('domain', ['report', 'archive'])
def test_database_source_rejects_mixed_env_without_db_access(monkeypatch, database_selection, domain) -> None:
    app = database_selection(domain)
    app.config[f'{domain.upper()}_S3_ACCESS_KEY_ID'] = 'synthetic'
    row = Mock(side_effect=AssertionError('unexpected credential read'))
    monkeypatch.setattr(database_cutover, '_row', row)
    with app.app_context(), pytest.raises(ValueError, match='Ambiguous'):
        database_cutover._selected_row(domain, secrets=True)
    row.assert_not_called()


@pytest.mark.parametrize('domain', ['report', 'archive'])
def test_database_read_rejects_native_overlay(monkeypatch, database_selection, domain) -> None:
    app = database_selection(domain)
    monkeypatch.setenv('KAORI_ARCHIVE_NATIVE_ACTIVE', 'true')
    row = Mock(side_effect=AssertionError('unexpected credential read'))
    monkeypatch.setattr(database_cutover, '_row', row)
    with app.app_context(), pytest.raises(ValueError, match='Native storage cutover'):
        database_cutover._selected_row(domain, secrets=True)
    row.assert_not_called()


@pytest.mark.parametrize('domain', ['report', 'archive'])
@pytest.mark.parametrize('proof', [None, 'stale'])
def test_unverified_generation_does_not_load_secrets(monkeypatch, database_selection, domain, proof) -> None:
    app = database_selection(domain)
    row = Mock(return_value=SimpleNamespace(verified_target_digest=proof))
    monkeypatch.setattr(database_cutover, '_row', row)
    monkeypatch.setattr(database_cutover, 'qualification_digest', Mock(return_value='verified'))
    with app.app_context(), pytest.raises(RuntimeError, match='unqualified'):
        resolve_database_pair(domain)
    row.assert_called_once_with(domain, 'a' * 32)


@pytest.mark.parametrize('domain', ['report', 'archive'])
@pytest.mark.parametrize('changed', ['proof', 'trust', None])
def test_exact_pair_read_rechecks_generation(monkeypatch, database_selection, domain, changed) -> None:
    app = database_selection(domain)
    metadata = SimpleNamespace(verified_target_digest='verified')
    pair = SimpleNamespace(verified_target_digest='stale' if changed == 'proof' else 'verified')
    row = Mock(side_effect=[metadata, pair])
    monkeypatch.setattr(database_cutover, '_row', row)
    monkeypatch.setattr(
        database_cutover,
        'qualification_digest',
        Mock(side_effect=['verified', 'changed' if changed == 'trust' else 'verified']),
    )
    with app.app_context():
        if changed is None:
            assert database_cutover._selected_row(domain, secrets=True) is pair
        else:
            with pytest.raises(ValueError, match='not verified'):
                database_cutover._selected_row(domain, secrets=True)
    assert row.call_args_list == [call(domain, 'a' * 32), call(domain, 'a' * 32, secrets=True)]


@pytest.mark.parametrize('domain', ['report', 'archive'])
@pytest.mark.parametrize('same_target', [True, False])
def test_digest_requires_independent_peer_target(monkeypatch, database_selection, domain, same_target) -> None:
    app = database_selection(domain)
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    for name in ('REPORT', 'ARCHIVE'):
        destination = {
            'ENDPOINT_URL': 'https://s3.example.invalid',
            'BUCKET': 'shared' if same_target else name.lower(),
            'REGION': 'us-east-1',
            'PREFIX': name.lower(),
            'FORCE_PATH_STYLE': True,
        }
        for suffix, value in destination.items():
            key = f'{name}_S3_{suffix}'
            app.config[key] = value
            if name == 'ARCHIVE':
                monkeypatch.setenv(key, 'true' if value is True else str(value))
    row = SimpleNamespace(
        revision='a' * 32,
        endpoint_url='https://s3.example.invalid',
        bucket='shared' if same_target else domain,
        region='us-east-1',
        prefix=domain,
        force_path_style=True,
    )
    with app.app_context():
        if same_target:
            with pytest.raises(ValueError, match='independent'):
                qualification_digest(domain, row)
        else:
            assert len(qualification_digest(domain, row)) == 64


@pytest.mark.parametrize('domain', ['report', 'archive'])
@pytest.mark.parametrize('revision', ['a' * 32, 'b' * 32])
def test_rotation_and_rollback_use_explicit_pin(monkeypatch, database_selection, domain, revision) -> None:
    app = database_selection(domain)
    key = f'{domain.upper()}_S3_DATABASE_REVISION'
    app.config[key] = revision
    monkeypatch.setenv(key, revision)
    selected = SimpleNamespace(revision=revision, verified_target_digest='verified')
    row = Mock(return_value=selected)
    latest = Mock(side_effect=AssertionError('implicit latest generation selection'))
    monkeypatch.setattr(database_cutover, '_row', row)
    monkeypatch.setattr(database_cutover, 'latest_candidate', latest)
    monkeypatch.setattr(database_cutover, 'qualification_digest', Mock(return_value='verified'))
    with app.app_context():
        assert database_cutover._selected_row(domain, secrets=True) is selected
    assert row.call_args_list == [call(domain, revision), call(domain, revision, secrets=True)]
    latest.assert_not_called()


@pytest.mark.parametrize(
    'field, value, reason',
    [
        ('endpoint_url', 'https://other.example.invalid', 'endpoint'),
        ('bucket', 'other-bucket', 'bucket'),
        ('region', 'eu-west-1', 'region'),
        ('prefix', 'other-prefix', 'prefix'),
        ('force_path_style', False, 'addressing style'),
    ],
)
def test_legacy_report_target_mismatch_has_specific_bounded_reason(field, value, reason):
    app = Flask(__name__)
    app.config.update(
        REPORT_S3_ENDPOINT_URL='https://s3.example.invalid',
        REPORT_S3_BUCKET='reports',
        REPORT_S3_REGION='us-east-1',
        REPORT_S3_PREFIX='reports',
        REPORT_S3_FORCE_PATH_STYLE=True,
    )
    row = SimpleNamespace(
        endpoint_url='https://s3.example.invalid',
        bucket='reports',
        region='us-east-1',
        prefix='reports',
        force_path_style=True,
    )
    with app.app_context():
        database_cutover._require_legacy_destination('report', row)
        setattr(row, field, value)
        with pytest.raises(ValueError, match=f'^Storage {reason} differs from the deployment target.$'):
            database_cutover._require_legacy_destination('report', row)
