"""Create-only nonsecret account volume scope and exact source bytes."""

from pathlib import Path

import pytest

from scripts.devcontainer.worker_result_identity import (
    identity_source_bytes,
    identity_volume_name,
    prepare_identity_volume,
    qualified_identity_volume,
)

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
NONCE = 'b' * 64


def test_exact_public_identity_file_bytes():
    records = identity_source_bytes(Path(__file__).resolve().parents[2])
    for name, body in records.items():
        rows = [line.split(b':') for line in body.splitlines()]
        assert len([row for row in rows if row[2] == b'1000']) == 1
        assert rows[-1][0] == b'kaori-facts' and rows[-1][1] == b'x'
        assert rows[-1][2] == b'1000'
        if name == 'passwd':
            assert rows[-1][3] == b'1000' and rows[-1][-1] == b'/usr/sbin/nologin'


@pytest.mark.parametrize('drift', [None, 'name', 'nonce', 'project', 'driver', 'options', 'scope', 'extra_label'])
def test_exact_attempt_volume_readback(drift):
    row = {
        'Name': identity_volume_name(PROJECT, NONCE),
        'Driver': 'local',
        'Scope': 'local',
        'Labels': {'kaori.result.identity-nonce': NONCE, 'kaori.result.identity-project': PROJECT},
        'Options': None,
    }
    if drift == 'name':
        row['Name'] = 'other'
    elif drift == 'nonce':
        row['Labels']['kaori.result.identity-nonce'] = 'c' * 64
    elif drift == 'project':
        row['Labels']['kaori.result.identity-project'] = 'other'
    elif drift == 'driver':
        row['Driver'] = 'other'
    elif drift == 'options':
        row['Options'] = {'device': 'foreign'}
    elif drift == 'scope':
        row['Scope'] = 'global'
    elif drift == 'extra_label':
        row['Labels']['foreign'] = '1'
    assert qualified_identity_volume(PROJECT, NONCE, row) == (drift is None)


def test_existing_volume_refuses_before_write(monkeypatch):
    from scripts.devcontainer import worker_result_identity as svc

    calls = []

    def docker(*args, **_kwargs):
        calls.append(args)
        return identity_volume_name(PROJECT, NONCE)

    monkeypatch.setattr(svc, '_docker', docker)
    with pytest.raises(ValueError):
        prepare_identity_volume(PROJECT, NONCE, 'sha256:' + 'd' * 64, Path(__file__).resolve().parents[2])
    assert calls == [('volume', 'ls', '--format', '{{.Name}}')]


def test_attempt_public_release_pins_are_exact():
    from hashlib import sha256

    from scripts.devcontainer.worker_result_identity import RELEASE_FILES, public_release_bytes, public_release_hashes

    root = Path(__file__).resolve().parents[2]
    body = public_release_bytes(root)
    assert set(body) == set(RELEASE_FILES)
    assert public_release_hashes(root) == {
        k: sha256((root / '.devcontainer' / k).read_bytes()).hexdigest() for k in RELEASE_FILES
    }
