"""Synthetic host preparation contracts; no privileged writes or Docker."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('native_host_prepare', ROOT / 'deploy/server/prepare-native-host.py')
assert spec and spec.loader
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


def test_native_templates_use_local_storage_and_exact_selectors():
    text = prepare.app_config('kaori.test.internal', 'admin@test.internal')
    for key in ('REPORT_STORAGE_BACKEND', 'ARCHIVE_STORAGE_BACKEND',
                'REPORT_LOCAL_STORAGE_DIR', 'ARCHIVE_LOCAL_STORAGE_DIR'):
        assert not any(line.startswith(key + '=') for line in text.splitlines())
    assert 'KAORI_PUBLIC_BASE_URL=https://kaori.test.internal\n' in text
    assert 'ADMIN_EMAIL=admin@test.internal\n' in text
    selectors = prepare.selectors()
    assert selectors.count('_OPENBAO_VERSION=1\n') == 5


def test_generated_deploy_env_rejects_shell_interpolation():
    with pytest.raises(RuntimeError):
        prepare.env_text({'KEY': '$(id)'})
    with pytest.raises(RuntimeError):
        prepare.env_text({'KEY': 'a\nb'})
    assert prepare.env_text({'KEY': 'safe-value'}) == 'KEY=safe-value\n'


def test_preparation_exclusive_and_no_runtime_start():
    source = (ROOT / 'deploy/server/prepare-native-host.py').read_text()
    assert 'os.O_EXCL' in source
    assert 'exist_ok=False' in source
    assert 'host-prepare-pending' in source
    assert 'secrets.token_hex(32)' in source
    assert 'sslserver' in source and 'subjectAltName' in source
    assert 'no services started' in source
    assert 'docker compose up' not in source
    assert 'operator init' not in source
