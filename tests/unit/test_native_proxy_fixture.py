"""Source and host-only qualification for the disposable proxy fixture (#5756)."""
from copy import deepcopy
import shutil

import pytest

from scripts.devcontainer import qualify_native_proxy as fixture


@pytest.mark.skipif(not shutil.which('openssl'), reason='host OpenSSL unavailable')
def test_synthetic_certificate_generation(tmp_path):
    fixture.generate_certificates(tmp_path)
    assert (tmp_path / 'reader.crt').read_bytes() != (tmp_path / 'wrong.crt').read_bytes()
    assert (tmp_path / 'reader.key').read_bytes() != (tmp_path / 'wrong.key').read_bytes()
    assert all((tmp_path / name).is_file() for name in ('ca.crt', 'server.crt', 'server.key'))


@pytest.mark.parametrize('changes', [
    {'NetworkMode': 'bridge'}, {'Privileged': True}, {'ReadonlyRootfs': False},
    {'PortBindings': {'8200/tcp': [{'HostPort': '8200'}]}},
])
def test_fixture_container_isolation(changes):
    row = {'HostConfig': {'NetworkMode': 'none', 'Privileged': False, 'ReadonlyRootfs': True}, 'Mounts': []}
    assert fixture.qualified_container(row)
    row['HostConfig'].update(changes)
    assert not fixture.qualified_container(row)


def test_bind_mount_denied():
    row = {'HostConfig': {'NetworkMode': 'none', 'Privileged': False, 'ReadonlyRootfs': True}, 'Mounts': []}
    changed = deepcopy(row)
    changed['Mounts'].append({'Type': 'bind'})
    assert not fixture.qualified_container(changed)
