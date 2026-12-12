"""Offline Runner input assembly; synthetic source/SSH artifacts only."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.infrastructure_automation import remote_preflight_source as source
from app.infrastructure_automation import remote_runner_inputs as service
from app.infrastructure_automation.ephemeral_ssh import EphemeralSSHFiles
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_runner_settings import (
    remote_runner_settings,
    require_effective_runner_settings,
    write_remote_runner_settings,
)
from app.infrastructure_automation.source import AutomationPilotDenied

_TARGETS = tuple(
    RemoteFactsTarget(f'kaori-{i}', f'00000000-0000-4000-8000-{i:012d}', role)
    for i, role in enumerate(('control_plane', 'worker', 'worker'), start=1)
)


def _file(path: Path, content: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    path.chmod(0o600)


@pytest.fixture
def artifacts(tmp_path, monkeypatch):
    root = tmp_path / 'source'
    root.mkdir(mode=0o700)
    pins = {}
    for name in source._EXPECTED_BLOBS:
        path = root / name
        _file(path, b'fixture')
        pins[name] = source._raw_blob(b'fixture')
        for parent in path.parents:
            if parent == root:
                break
            parent.chmod(0o700)
    monkeypatch.setattr(service, '_EXPECTED_BLOBS', pins)
    worker_tmpfs = tmp_path / 'worker-tmpfs'
    worker_tmpfs.mkdir(mode=0o700)
    monkeypatch.setattr(service, '_worker_tmpfs_root', lambda: worker_tmpfs)
    ssh_root = worker_tmpfs / 'ssh'
    ssh_root.mkdir(mode=0o700)
    for filename in ('ssh_config', 'known_hosts', 'kaori-1.key', 'kaori-2.key', 'kaori-3.key'):
        _file(ssh_root / filename, b'fixture-not-credential')
    inventory = ssh_root / 'inventory.ini'
    _file(inventory, b'[kaori_remote_pilot]\nkaori-1\nkaori-2\nkaori-3\n')
    return (
        source.RemoteSourceSnapshot(root, source.RemoteSourceReview(source.REMOTE_CANDIDATE_SHA, 'a' * 64)),
        EphemeralSSHFiles(ssh_root / 'ssh_config', ssh_root / 'known_hosts', inventory),
    )


def test_fixed_inputs_without_environment_inheritance(artifacts, monkeypatch):
    snapshot, ssh = artifacts
    monkeypatch.setenv('ANSIBLE_CONFIG', '/foreign')
    monkeypatch.setenv('ANSIBLE_SSH_ARGS', 'foreign')
    monkeypatch.setenv('ANSIBLE_SSH_USETTY', 'True')
    monkeypatch.setenv('FIXTURE_TOKEN', 'secret')
    with service.prepare_remote_runner_inputs(snapshot, ssh, _TARGETS) as result:
        root = result.private_data_dir
        env = dict(result.replacement_environment)
        assert result.execution_authorized is False
        assert result.project_dir == snapshot.root / 'ansible/playbooks'
        assert result.playbook == 'linux_remote_preflight.yml'
        assert result.limit == source.REMOTE_GROUP
        assert result.inventory == ssh.inventory
        assert root.parent == ssh.config.parent.parent
        assert env['ANSIBLE_CONFIG'] == str(snapshot.root / 'ansible/ansible.cfg')
        assert env['ANSIBLE_SSH_ARGS'] == ssh.ssh_args
        assert env['ANSIBLE_SSH_USETTY'] == 'False'
        assert env['ANSIBLE_HOST_KEY_CHECKING'] == 'True'
        assert env['ANSIBLE_SSH_COMMON_ARGS'] == env['ANSIBLE_SSH_EXTRA_ARGS'] == ''
        assert 'FIXTURE_TOKEN' not in env
        assert env['TMPDIR'] == str(root / 'tmp')
        for directory in (root, root / 'home', root / 'local', root / 'tmp', root / 'env'):
            assert directory.stat().st_mode & 0o777 == 0o700
        settings = root / 'env/settings'
        assert settings.stat().st_mode & 0o777 == 0o600
        assert json.loads(settings.read_text()) == remote_runner_settings()
        assert {path.name for path in settings.parent.iterdir()} == {'settings'}
    assert not root.exists()


@pytest.mark.parametrize(
    'drift',
    [
        'source_bytes',
        'extra_source',
        'extra_directory',
        'source_mode',
        'source_symlink',
        'ssh_mode',
        'ssh_symlink',
        'extra_ssh',
        'inventory',
        'foreign_alias',
        'topology',
        'authorized',
        'source_revision',
    ],
)
def test_input_drift_denies(artifacts, drift):
    snapshot, ssh = artifacts
    targets = _TARGETS
    playbook = snapshot.root / source.REMOTE_PLAYBOOK
    if drift == 'source_bytes':
        playbook.write_bytes(b'changed')
    elif drift == 'extra_source':
        _file(snapshot.root / 'extra.py', b'fixture')
    elif drift == 'extra_directory':
        (snapshot.root / 'extra').mkdir()
    elif drift == 'source_revision':
        snapshot = replace(snapshot, review=replace(snapshot.review, revision='a' * 40))
    elif drift == 'source_mode':
        playbook.chmod(0o644)
    elif drift == 'source_symlink':
        playbook.unlink()
        playbook.symlink_to(snapshot.root / 'ansible/ansible.cfg')
    elif drift == 'ssh_mode':
        ssh.config.chmod(0o644)
    elif drift == 'ssh_symlink':
        ssh.config.unlink()
        ssh.config.symlink_to(ssh.known_hosts)
    elif drift == 'extra_ssh':
        _file(ssh.config.parent / 'extra', b'fixture')
    elif drift == 'inventory':
        ssh.inventory.write_bytes(b'[kaori_remote_pilot]\nkaori-1 ansible_connection=local\n')
    elif drift == 'foreign_alias':
        targets = (replace(targets[0], alias='kaori-9'), *targets[1:])
    elif drift == 'topology':
        targets = (replace(targets[0], role='worker'), *targets[1:])
    else:
        snapshot = replace(snapshot, execution_authorized=True)
    with pytest.raises(AutomationPilotDenied):
        with service.prepare_remote_runner_inputs(snapshot, ssh, targets):
            pytest.fail('Unqualified artifacts yielded inputs')


def test_workspace_cleanup_on_consumer_failure(artifacts):
    with pytest.raises(RuntimeError, match='fixture'):
        with service.prepare_remote_runner_inputs(*artifacts, _TARGETS) as result:
            root = result.private_data_dir
            raise RuntimeError('fixture')
    assert not root.exists()


def test_real_source_snapshot_composes_with_input_assembler(artifacts, monkeypatch):
    snapshot, ssh = artifacts
    monkeypatch.setattr(source, '_EXPECTED_BLOBS', service._EXPECTED_BLOBS)
    contents = {name: (snapshot.root / name).read_bytes() for name in service._EXPECTED_BLOBS}
    monkeypatch.setattr(source, '_review_source_bytes', lambda path: (snapshot.review, contents))
    with source.prepare_remote_source_candidate(str(snapshot.root)) as prepared:
        with service.prepare_remote_runner_inputs(prepared, ssh, _TARGETS) as result:
            assert result.project_dir == prepared.root / 'ansible/playbooks'
            assert result.execution_authorized is False
        assert not result.private_data_dir.exists()
    assert not prepared.root.exists()


def test_workspace_has_no_disk_fallback(artifacts, monkeypatch, tmp_path):
    def denied():
        raise AutomationPilotDenied('fixture tmpfs unavailable')

    monkeypatch.setattr(service, '_worker_tmpfs_root', denied)
    with pytest.raises(AutomationPilotDenied):
        with service.prepare_remote_runner_inputs(*artifacts, _TARGETS):
            pytest.fail('Unqualified mount yielded inputs')
    monkeypatch.setattr(service, '_worker_tmpfs_root', lambda: tmp_path / 'foreign')
    with pytest.raises(AutomationPilotDenied):
        with service.prepare_remote_runner_inputs(*artifacts, _TARGETS):
            pytest.fail('Foreign SSH bundle yielded inputs')


@pytest.mark.parametrize(
    'key,value',
    [
        ('suppress_output_file', False),
        ('suppress_ansible_output', 1),
        ('job_timeout', 0),
        ('idle_timeout', 30.0),
        ('job_timeout', None),
    ],
)
def test_effective_settings_must_match_exact_types_and_values(key, value):
    config = SimpleNamespace(**remote_runner_settings())
    require_effective_runner_settings(config)
    setattr(config, key, value)
    with pytest.raises(AutomationPilotDenied):
        require_effective_runner_settings(config)


@pytest.mark.parametrize('drift', ['existing', 'symlink', 'public_root'])
def test_settings_writer_never_overwrites_or_follows_foreign_env(tmp_path, drift):
    root = tmp_path / 'root'
    root.mkdir(mode=0o700)
    foreign = tmp_path / 'foreign'
    foreign.mkdir(mode=0o700)
    sentinel = foreign / 'settings'
    sentinel.write_text('preserve')
    if drift == 'existing':
        write_remote_runner_settings(root)
    elif drift == 'symlink':
        (root / 'env').symlink_to(foreign, target_is_directory=True)
    else:
        root.chmod(0o755)
    with pytest.raises(AutomationPilotDenied):
        write_remote_runner_settings(root)
    assert sentinel.read_text() == 'preserve'


def test_fixed_settings_mapping_is_fresh():
    first = remote_runner_settings()
    first['job_timeout'] = 0
    assert remote_runner_settings() == {
        'suppress_output_file': True,
        'suppress_ansible_output': True,
        'job_timeout': 60,
        'idle_timeout': 30,
    }
