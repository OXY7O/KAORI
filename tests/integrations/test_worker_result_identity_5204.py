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


def test_combined_release_namespace_is_distinct_and_byte_bound(tmp_path):
    from shutil import copyfile

    from scripts.devcontainer.worker_combined_technical_public_release import (
        release_digest,
        release_mounts,
        release_volume_name,
    )
    from scripts.devcontainer.worker_result_identity import RELEASE_FILES

    source = Path(__file__).resolve().parents[2]
    (tmp_path / '.devcontainer').mkdir()
    for name in RELEASE_FILES:
        copyfile(source / '.devcontainer' / name, tmp_path / '.devcontainer' / name)
    assert release_volume_name(PROJECT, NONCE) != identity_volume_name(PROJECT, NONCE)
    assert release_volume_name(PROJECT, NONCE) != release_volume_name(PROJECT, 'c' * 64)
    mounts = release_mounts(PROJECT, NONCE)
    assert len(mounts) == 4 and all('volume-nocopy,readonly' in x for x in mounts[1::2])
    digest = release_digest(tmp_path)
    assert digest == release_digest(source)
    with (tmp_path / '.devcontainer/automation-worker-release.json').open('ab') as stream:
        stream.write(b' ')
    assert release_digest(tmp_path) != digest
    (tmp_path / '.devcontainer/automation-worker-image').unlink()
    (tmp_path / '.devcontainer/automation-worker-image').symlink_to(source / '.devcontainer/automation-worker-image')
    with pytest.raises(ValueError):
        release_digest(tmp_path)


def test_release_only_stage_does_not_include_nss_files(monkeypatch):
    from scripts.devcontainer import worker_result_identity as svc

    captured = []
    monkeypatch.setattr(svc, '_prepare_public_volume', lambda *args: captured.append(args) or 'created')
    assert (
        svc.prepare_release_volume(PROJECT, NONCE, 'sha256:' + 'd' * 64, Path(__file__).resolve().parents[2])
        == 'created'
    )
    assert set(captured[0][3]) == set(svc.RELEASE_FILES)
