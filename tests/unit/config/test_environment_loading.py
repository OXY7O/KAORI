"""Configuration bootstrap ownership and default precedence (#5603, #3413)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.config import environment


def _process_env(monkeypatch: pytest.MonkeyPatch, values: dict[str, str]) -> None:
    monkeypatch.setattr(environment, 'os', SimpleNamespace(getenv=values.get, environ=values))


def test_default_dotenv_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    values = {'APP_ENV': 'test', 'SYNTHETIC_OS': 'process', 'SYNTHETIC_EMPTY': ''}
    _process_env(monkeypatch, values)
    monkeypatch.setattr(environment, 'BASE_DIR', tmp_path)
    (tmp_path / '.env').write_text(
        'APP_ENV=development\nSYNTHETIC_OS=base\nSYNTHETIC_EMPTY=base\n'
        'SYNTHETIC_LAYER=base\nSYNTHETIC_BASE=base\n',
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
        'SYNTHETIC_LAYER': 'layer',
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
def test_dotenv_permission_failure_is_not_suppressed(
    monkeypatch: pytest.MonkeyPatch, mode: str | None
) -> None:
    values = {} if mode is None else {'KAORI_CONFIG_ENV_MODE': mode}
    _process_env(monkeypatch, values)
    monkeypatch.setattr(environment, 'dotenv_values', Mock(side_effect=PermissionError('protected dotenv')))

    with pytest.raises(PermissionError, match='protected dotenv'):
        environment._load_environment_files()
