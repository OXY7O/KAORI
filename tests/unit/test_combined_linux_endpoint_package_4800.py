import os
import stat
from hashlib import sha256

import pytest

from scripts.devcontainer import combined_linux_endpoint_package as package


def test_exact_package_roundtrip_and_tamper(tmp_path):
    sources = {name: ('# ' + name + '\n').encode() for name in package.SOURCES}
    pins = {'cryptography': '50.0.0', 'cffi': '2.1.0', 'pycparser': '3.0'}
    wheels = {
        'cryptography-50.0.0-cp311-abi3-manylinux_2_34_x86_64.whl': b'wheel1',
        'cffi-2.1.0-cp312-cp312-manylinux2014_x86_64.manylinux_2_17_x86_64.whl': b'wheel2',
        'pycparser-3.0-py3-none-any.whl': b'wheel3',
    }
    tree = 'a' * 40
    raw = package.build_package(tree, sources, pins, wheels)
    assert raw == package.build_package(tree, dict(reversed(list(sources.items()))), pins, wheels)
    expected = sha256(raw).hexdigest()
    dest = tmp_path / 'endpoint'
    prior_umask = os.umask(0o002)
    try:
        manifest = package.extract_verified_package(raw, expected_sha256=expected, expected_tree=tree, destination=dest)
    finally:
        os.umask(prior_umask)
    assert stat.S_IMODE((dest / package.SOURCES[0]).stat().st_mode) == 0o644
    assert manifest['tree'] == tree
    assert (dest / package.SOURCES[0]).read_bytes() == sources[package.SOURCES[0]]
    assert '--hash=sha256:' in (dest / 'requirements.lock').read_text()
    with pytest.raises(ValueError):
        package.extract_verified_package(raw, expected_sha256=expected, expected_tree=tree, destination=dest)
    with pytest.raises(ValueError):
        package.extract_verified_package(
            raw + b'bad', expected_sha256=expected, expected_tree=tree, destination=tmp_path / 'wrong'
        )
    assert not (tmp_path / 'wrong').exists()
    with pytest.raises(ValueError):
        package.build_package(tree, dict(sources, **{'../escape': b'bad'}), pins, wheels)
    with pytest.raises(ValueError):
        package.build_package(tree, sources, pins, dict(wheels, **{'foreign.whl': b'bad'}))


def test_endpoint_install_excludes_ambient_python_pip_and_loader_config(tmp_path, monkeypatch):
    for key in ('PYTHONPATH', 'PYTHONHOME', 'PIP_TARGET', 'PIP_CONFIG_FILE', 'LD_PRELOAD'):
        monkeypatch.setenv(key, '/unexpected')
    env = package._isolated_env(tmp_path)
    assert env == {
        'PATH': '/usr/sbin:/usr/bin:/sbin:/bin',
        'HOME': str(tmp_path),
        'LANG': 'C.UTF-8',
        'PIP_CONFIG_FILE': '/dev/null',
    }
    parent = tmp_path / 'unsafe'
    parent.mkdir(mode=0o700)
    parent.chmod(0o777)
    with pytest.raises(ValueError):
        package._protected_directory(parent)
