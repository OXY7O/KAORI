"""Guard dedicated disposable-container fixture paths without starting providers."""

import inspect
from pathlib import Path

from scripts.devcontainer import qualify_native_proxy as proxy
from scripts.devcontainer import qualify_report_database_storage as report
from scripts.devcontainer import qualify_runtime_workload_native as native


def test_report_workspaces_are_owned_and_not_world_writable():
    source = inspect.getsource(report.main)
    assert report.PRIVATE.startswith('/run/')
    assert f'{report.PRIVATE}:rw,exec,nosuid,nodev,size=768m,uid=1000,gid=1000,mode=0700' == report.APP_WORKSPACE
    assert (
        f'{report.CLIENT_WORKSPACE}:rw,noexec,nosuid,nodev,size=32m,uid=1000,gid=1000,mode=0700' == report.MC_WORKSPACE
    )
    assert "'--tmpfs',\n                    APP_WORKSPACE," in source
    assert 'MC_WORKSPACE,' in source
    assert report.MC_CONFIG.startswith(report.CLIENT_WORKSPACE + '/')
    root = Path(report.__file__).with_name('report_database_fixture.py').read_text()
    assert f"ROOT = Path('{report.PRIVATE}')" in root


def test_proxy_material_stays_in_private_directory_under_dedicated_tmpfs():
    assert proxy.PRIVATE.startswith(proxy.FIXTURE_WORKSPACE + '/')
    assert proxy.FIXTURE_WORKSPACE.startswith('/run/')
    source = inspect.getsource(proxy.main)
    assert 'noexec,nosuid,nodev' in source
    assert 'umask 077; mkdir' in source
    for name in ('server.crt', 'server.key', 'ca.crt'):
        assert f'{proxy.PRIVATE}/{name}' in proxy.SERVER_CONFIG
    for name in ('active.crt', 'active.key', 'ca.crt'):
        assert f'{proxy.PRIVATE}/{name}' in proxy.PROXY_CONFIG


def test_native_configuration_uses_exclusive_private_workspace():
    source = inspect.getsource(native.main)
    assert native.FIXTURE_WORKSPACE.startswith('/run/')
    assert 'noexec,nosuid,nodev' in source
    assert 'umask 077' in native.FIXTURE_BOOT
    assert 'mktemp -d' in native.FIXTURE_BOOT
    assert '/tmp/' not in native.FIXTURE_BOOT
