"""Configuration bootstrap ownership and default precedence (#5603, #3413)."""

import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.config import environment


def _process_env(monkeypatch: pytest.MonkeyPatch, values: dict[str, str]) -> None:
    monkeypatch.setattr(environment, 'os', SimpleNamespace(getenv=values.get, environ=values))


def test_single_dotenv_process_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    values = {'APP_ENV': 'test', 'SYNTHETIC_OS': 'process', 'SYNTHETIC_EMPTY': ''}
    _process_env(monkeypatch, values)
    monkeypatch.setattr(environment, 'BASE_DIR', tmp_path)
    (tmp_path / '.env').write_text(
        'APP_ENV=development\nSYNTHETIC_OS=base\nSYNTHETIC_EMPTY=base\nSYNTHETIC_LAYER=base\nSYNTHETIC_BASE=base\n',
        encoding='utf-8',
    )
    (tmp_path / '.env.test').write_text(
        'SYNTHETIC_OS=layer\nSYNTHETIC_LAYER=layer\n',
        encoding='utf-8',
    )

    environment._load_environment_files()

    assert values == {
        'APP_ENV': 'test',
        'SYNTHETIC_OS': 'process',
        'SYNTHETIC_EMPTY': '',
        'SYNTHETIC_LAYER': 'base',
        'SYNTHETIC_BASE': 'base',
    }


def test_process_only_never_accesses_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {'KAORI_CONFIG_ENV_MODE': 'process', 'SYNTHETIC_OS': 'injected'}
    _process_env(monkeypatch, values)
    loader = Mock(side_effect=PermissionError('protected dotenv'))
    monkeypatch.setattr(environment, 'dotenv_values', loader)

    environment._load_environment_files()

    loader.assert_not_called()
    assert values == {'KAORI_CONFIG_ENV_MODE': 'process', 'SYNTHETIC_OS': 'injected'}


@pytest.mark.parametrize('mode', ['', 'unknown', 'PROCESS'])
def test_unknown_mode_fails_before_dotenv(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    _process_env(monkeypatch, {'KAORI_CONFIG_ENV_MODE': mode})
    loader = Mock()
    monkeypatch.setattr(environment, 'dotenv_values', loader)

    with pytest.raises(ValueError, match='Unsupported KAORI_CONFIG_ENV_MODE'):
        environment._load_environment_files()

    loader.assert_not_called()


@pytest.mark.parametrize('mode', [None, 'dotenv'])
def test_dotenv_permission_failure_is_not_suppressed(monkeypatch: pytest.MonkeyPatch, mode: str | None) -> None:
    values = {} if mode is None else {'KAORI_CONFIG_ENV_MODE': mode}
    _process_env(monkeypatch, values)
    monkeypatch.setattr(environment, 'dotenv_values', Mock(side_effect=PermissionError('protected dotenv')))

    with pytest.raises(PermissionError, match='protected dotenv'):
        environment._load_environment_files()


@pytest.mark.parametrize('app_env', ['development', 'production'])
def test_archive_defaults_never_inherit_report_target(
    monkeypatch: pytest.MonkeyPatch, app_env: str
) -> None:
    monkeypatch.setenv('APP_ENV', app_env)
    monkeypatch.setenv('KAORI_CONFIG_ENV_MODE', 'process')
    report = {
        'STORAGE_BACKEND': 's3',
        'LOCAL_STORAGE_DIR': 'instance/report-only',
        'S3_BUCKET': 'report-bucket',
        'S3_REGION': 'report-region',
        'S3_ENDPOINT_URL': 'https://report.example.invalid',
        'S3_PREFIX': 'report-only',
        'S3_FORCE_PATH_STYLE': 'true',
        'S3_ACCESS_KEY_ID': 'report-access',
        'S3_SECRET_ACCESS_KEY': 'report-secret',
        'S3_CA_BUNDLE': '/report-only-ca.pem',
        'S3_CREDENTIAL_SOURCE': 'env',
    }
    for key, value in report.items():
        monkeypatch.setenv(f'REPORT_{key}', value)
        monkeypatch.delenv(f'ARCHIVE_{key}', raising=False)

    source = Path(__file__).resolve().parents[3] / 'app/config/default.py'
    config = runpy.run_path(str(source))['Config']

    assert config.REPORT_STORAGE_BACKEND == 's3'
    assert config.ARCHIVE_STORAGE_BACKEND == 'local'
    assert Path(config.ARCHIVE_LOCAL_STORAGE_DIR) == source.parents[2] / 'instance'
    assert config.ARCHIVE_S3_BUCKET == ''
    assert config.ARCHIVE_S3_REGION == 'us-east-1'
    assert config.ARCHIVE_S3_ENDPOINT_URL is None
    assert config.ARCHIVE_S3_PREFIX == ''
    assert config.ARCHIVE_S3_FORCE_PATH_STYLE is False
    assert config.ARCHIVE_S3_ACCESS_KEY_ID is None
    assert config.ARCHIVE_S3_SECRET_ACCESS_KEY is None
    assert config.ARCHIVE_S3_CA_BUNDLE is None

    monkeypatch.setenv('ARCHIVE_STORAGE_BACKEND', 's3')
    monkeypatch.setenv('ARCHIVE_S3_BUCKET', 'archive-bucket')
    monkeypatch.setenv('ARCHIVE_S3_ACCESS_KEY_ID', 'archive-access')
    monkeypatch.setenv('ARCHIVE_S3_SECRET_ACCESS_KEY', 'archive-secret')
    config = runpy.run_path(str(source))['Config']
    assert config.ARCHIVE_STORAGE_BACKEND == 's3'
    assert config.ARCHIVE_S3_BUCKET == 'archive-bucket'
    assert config.ARCHIVE_S3_ACCESS_KEY_ID == 'archive-access'
    assert config.ARCHIVE_S3_SECRET_ACCESS_KEY == 'archive-secret'


@pytest.mark.parametrize('app_env', ['development', 'production'])
def test_generated_report_retention_ignores_retired_aliases(
    monkeypatch: pytest.MonkeyPatch, app_env: str
) -> None:
    monkeypatch.setenv('APP_ENV', app_env)
    monkeypatch.setenv('KAORI_CONFIG_ENV_MODE', 'process')
    monkeypatch.setenv('REPORT_RETENTION_DAYS', '1')
    monkeypatch.setenv('REPORT_ARCHIVE_RETENTION_DAYS', '2')
    monkeypatch.delenv('GENERATED_REPORT_RETENTION_DAYS', raising=False)
    monkeypatch.delenv('GENERATED_REPORT_ARCHIVE_RETENTION_DAYS', raising=False)
    source = Path(__file__).resolve().parents[3] / 'app/config/default.py'
    config = runpy.run_path(str(source))['Config']
    assert config.GENERATED_REPORT_RETENTION_DAYS == 90
    assert config.GENERATED_REPORT_ARCHIVE_RETENTION_DAYS == 365
    assert not hasattr(config, 'REPORT_RETENTION_DAYS')
    assert not hasattr(config, 'REPORT_ARCHIVE_RETENTION_DAYS')
    monkeypatch.setenv('GENERATED_REPORT_RETENTION_DAYS', '120')
    monkeypatch.setenv('GENERATED_REPORT_ARCHIVE_RETENTION_DAYS', '400')
    config = runpy.run_path(str(source))['Config']
    assert config.GENERATED_REPORT_RETENTION_DAYS == 120
    assert config.GENERATED_REPORT_ARCHIVE_RETENTION_DAYS == 400


def test_runtime_environment_never_selects_another_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    values = {'APP_ENV': 'production'}
    _process_env(monkeypatch, values)
    monkeypatch.setattr(environment, 'BASE_DIR', tmp_path)
    loader = Mock(return_value={'SYNTHETIC': 'canonical'})
    monkeypatch.setattr(environment, 'dotenv_values', loader)

    environment._load_environment_files()

    loader.assert_called_once_with(tmp_path / '.env')
    assert values['SYNTHETIC'] == 'canonical'
