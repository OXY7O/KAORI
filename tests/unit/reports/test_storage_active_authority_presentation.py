"""Report storage UI uses actual active authority without leaking legacy targets."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.artifact_storage import database_cutover, local_profile, runtime_lock
from app.artifact_storage.runtime_state import RuntimeSelection
from app.reports.export.service import get_report_staging_dir
from app.reports.storage import health, state


def test_committed_s3_presentation_never_reads_legacy_target(monkeypatch):
    app = Flask(__name__)
    app.config['REPORT_S3_BUCKET'] = 'legacy'
    monkeypatch.setattr(runtime_lock, 'runtime_status_selection', Mock(
        return_value=RuntimeSelection('committed', 's3', 'revision', 4, 'digest'),
    ))
    monkeypatch.setattr(database_cutover, 'require_custodied_generation', Mock(return_value=SimpleNamespace(
        approved_target_digest='digest', endpoint_url='https://storage.example.test',
        bucket='committed', region='us-east-1', prefix='reports', force_path_style=True,
    )))
    legacy = Mock()
    monkeypatch.setattr(health, 'build_s3_storage_health', legacy)
    with app.app_context():
        result = health.build_report_storage_configuration('s3')
    assert result['configuration_authority'] == 'committed'
    assert result['s3']['bucket'] == 'committed'
    assert result['s3']['credential_mode'] == 'Encrypted PostgreSQL'
    legacy.assert_not_called()


def test_fenced_presentation_has_no_target(monkeypatch):
    app = Flask(__name__)
    monkeypatch.setattr(runtime_lock, 'runtime_status_selection', Mock(
        return_value=RuntimeSelection('fenced', 's3', 'revision', 4),
    ))
    legacy = Mock()
    monkeypatch.setattr(health, 'build_s3_storage_health', legacy)
    with app.app_context():
        result = health.build_report_storage_configuration('s3')
    assert result['configuration_authority'] == 'fenced'
    assert result['local'] is None and result['s3'] is None
    legacy.assert_not_called()


def test_committed_local_root_uses_exact_profile(monkeypatch, tmp_path):
    app = Flask(__name__)
    monkeypatch.setattr(runtime_lock, 'runtime_status_selection', Mock(
        return_value=RuntimeSelection('committed', 'local', None, 4, 'digest'),
    ))
    monkeypatch.setattr(local_profile, 'require_local_profile', Mock(return_value=SimpleNamespace(
        verified_digest='digest', root_dir=str(tmp_path),
    )))
    with app.app_context():
        result = health.build_report_storage_configuration('local')
    assert result['local']['root_path'] == str(tmp_path)


def test_committed_digest_mismatch_denies_presentation(monkeypatch):
    app = Flask(__name__)
    monkeypatch.setattr(runtime_lock, 'runtime_status_selection', Mock(
        return_value=RuntimeSelection('committed', 's3', 'revision', 4, 'digest'),
    ))
    monkeypatch.setattr(database_cutover, 'require_custodied_generation', Mock(return_value=SimpleNamespace(
        approved_target_digest='wrong',
    )))
    with app.app_context(), pytest.raises(ValueError, match='target differs'):
        health.build_report_storage_configuration('s3')


@pytest.mark.parametrize('backend,revision', [('local', None), ('s3', 'revision')])
def test_committed_scratch_paths_ignore_domain_env(monkeypatch, tmp_path, backend, revision):
    app = Flask(__name__, instance_path=str(tmp_path))
    app.config.update(REPORT_RENDER_STAGING_DIR='/obsolete/render', REPORT_DOWNLOAD_CACHE_DIR='/obsolete/cache')
    monkeypatch.setattr(runtime_lock, 'runtime_status_selection', Mock(
        return_value=RuntimeSelection('committed', backend, revision, 4, 'digest'),
    ))
    with app.app_context():
        assert health.get_render_staging_path() == tmp_path / 'report-render-staging'
        assert get_report_staging_dir() == tmp_path / 'report-render-staging'
        assert health.get_download_cache_path() == tmp_path / 'committed-artifact-cache'


def test_legacy_report_render_path_preserved(monkeypatch, tmp_path):
    app = Flask(__name__, instance_path=str(tmp_path))
    monkeypatch.setattr(runtime_lock, 'runtime_status_selection', Mock(
        return_value=RuntimeSelection('legacy', None, None, 0),
    ))
    with app.app_context():
        assert get_report_staging_dir() == tmp_path / 'report-render-staging'
        app.config['REPORT_RENDER_STAGING_DIR'] = str(tmp_path / 'legacy')
        assert get_report_staging_dir() == tmp_path / 'legacy'


@pytest.mark.parametrize('backend,revision', [('local', None), ('s3', 'revision')])
def test_committed_readiness_expiry_ignores_legacy_env(monkeypatch, backend, revision):
    app = Flask(__name__)
    app.config.update(REPORT_STORAGE_HEALTH_STALE_SECONDS=3600, REPORT_STORAGE_HEALTH_STATE_TTL_SECONDS=86400)
    monkeypatch.setattr(runtime_lock, 'runtime_status_selection', Mock(
        return_value=RuntimeSelection('committed', backend, revision, 4, 'digest'),
    ))
    with app.app_context():
        assert state._stale_after_seconds() == 120
        assert state._state_ttl_seconds() == 600


def test_legacy_readiness_expiry_preserves_config(monkeypatch):
    app = Flask(__name__)
    app.config.update(REPORT_STORAGE_HEALTH_STALE_SECONDS=180, REPORT_STORAGE_HEALTH_STATE_TTL_SECONDS=900)
    monkeypatch.setattr(runtime_lock, 'runtime_status_selection', Mock(
        return_value=RuntimeSelection('legacy', None, None, 0),
    ))
    with app.app_context():
        assert state._stale_after_seconds() == 180
        assert state._state_ttl_seconds() == 900
