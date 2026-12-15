"""Staged apply files stay private, inert, and confined to their own lifetime."""

import json
import os
import stat
from dataclasses import replace

import pytest

from app.infrastructure_automation.ephemeral_ssh import EphemeralSSHFiles
from app.infrastructure_automation.kubernetes import provision_runner_inputs as inputs
from app.infrastructure_automation.kubernetes.verification import ExpectedPilotNode
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def layout(tmp_path, monkeypatch):
    snapshot = tmp_path / 'source'
    snapshot.mkdir()
    for directory in ('roles', 'library'):
        (snapshot / directory).mkdir()
    (snapshot / 'cluster.yml').write_text('---\n', encoding='ascii')
    scratch = tmp_path / 'private'
    scratch.mkdir()
    monkeypatch.setattr(inputs, '_worker_tmpfs_root', lambda: scratch)
    targets = tuple(
        RemoteFactsTarget(f'kaori-{i}', f'00000000-0000-4000-8000-{i:012d}', role)
        for i, role in enumerate(('control_plane', 'worker', 'worker'), 1)
    )
    nodes = tuple(
        ExpectedPilotNode(target.asset_id, f'node-{i}', f'172.19.30.{i}', target.role)
        for i, target in enumerate(targets, 1)
    )
    return scratch, {
        'snapshot': snapshot,
        'targets': targets,
        'nodes': nodes,
        'pod_cidr': '10.233.64.0/18',
        'service_cidr': '10.233.0.0/18',
    }


def test_exact_inventory_and_profile_are_private_and_inert(layout):
    scratch, params = layout
    with inputs.stage_provision_runner_inputs(**params) as staged:
        tree = staged.inventory.parent
        assert tree.parent == scratch
        assert stat.S_IMODE(tree.stat().st_mode) == 0o700
        assert {p.name for p in tree.iterdir()} == {'inventory.yaml', 'ansible.cfg', 'env', 'home', 'local', 'tmp'}
        for name in ('home', 'local', 'tmp'):
            work_dir = tree / name
            assert work_dir.is_dir() and stat.S_IMODE(work_dir.stat().st_mode) == 0o700
            assert list(work_dir.iterdir()) == []
        for path in (staged.inventory, staged.profile.config, staged.profile.settings):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert staged.profile.playbook == 'cluster.yml'
        assert staged.profile.limit == 'k8s_cluster'
        assert 'ProxyCommand=/bin/false' in staged.profile.config.read_text()
        hosts = json.loads(staged.inventory.read_bytes())['all']['hosts']
        assert set(hosts) == {'kaori-1', 'kaori-2', 'kaori-3'}
        assert all(set(host) == {'ip', 'access_ip', 'kube_override_hostname'} for host in hosts.values())
        assert staged.execution_authorized is False
    assert list(scratch.iterdir()) == []


def test_invalid_topology_denied_before_creating_private_files(layout):
    scratch, params = layout
    params['nodes'] = (*params['nodes'][:2], replace(params['nodes'][2], address=params['nodes'][0].address))
    with pytest.raises(AutomationPilotDenied), inputs.stage_provision_runner_inputs(**params):
        pytest.fail('invalid inventory reached staging')
    assert list(scratch.iterdir()) == []


def test_no_symlink_entrypoint_and_no_residual_files(layout, tmp_path):
    scratch, params = layout
    playbook = params['snapshot'] / 'cluster.yml'
    playbook.unlink()
    other = tmp_path / 'other'
    other.write_text('---\n', encoding='ascii')
    playbook.symlink_to(other)
    with pytest.raises(AutomationPilotDenied), inputs.stage_provision_runner_inputs(**params):
        pytest.fail('symlink playbook reached staging')
    assert list(scratch.iterdir()) == []


def test_context_preserves_caller_error_and_removes_files(layout):
    scratch, params = layout
    with pytest.raises(ValueError, match='caller error'), inputs.stage_provision_runner_inputs(**params):
        raise ValueError('caller error')
    assert list(scratch.iterdir()) == []


def test_staged_root_accepts_only_private_replacement_environment(layout, tmp_path, monkeypatch):
    _, params = layout
    monkeypatch.setenv('SSH_AUTH_SOCK', '/untrusted/agent')
    monkeypatch.setenv('ANSIBLE_SSH_ARGS', '-o StrictHostKeyChecking=no')
    ssh_root = tmp_path / 'synthetic-ssh'
    ssh_root.mkdir(mode=0o700)
    ssh = EphemeralSSHFiles(ssh_root / 'ssh_config', ssh_root / 'known_hosts', ssh_root / 'inventory.ini')
    aliases = ('kaori-1', 'kaori-2', 'kaori-3')
    keys = tuple(ssh_root / (alias + '.key') for alias in aliases)
    for path in (ssh.config, ssh.known_hosts, ssh.inventory, *keys):
        path.write_bytes(b'fixture only\n')
        path.chmod(0o600)
    ssh.inventory.write_text('[kaori_remote_pilot]\n' + '\n'.join(aliases) + '\n', encoding='ascii')
    with inputs.stage_provision_runner_inputs(**params) as staged:
        root = staged.inventory.parent
        env = dict(inputs.build_staged_provision_environment(staged, ssh=ssh))
        assert env['HOME'] == str(root / 'home')
        assert env['ANSIBLE_LOCAL_TEMP'] == str(root / 'local')
        assert env['TMPDIR'] == str(root / 'tmp')
        assert env['ANSIBLE_SSH_ARGS'] == ssh.ssh_args
        assert 'SSH_AUTH_SOCK' not in env
        assert 'StrictHostKeyChecking=no' not in env['ANSIBLE_SSH_ARGS']
        assert staged.execution_authorized is False
    assert not root.exists()


@pytest.mark.parametrize('mismatch', ('inventory', 'extra_key', 'missing_key', 'key_mode'))
def test_staged_environment_rejects_nontarget_ssh_files(layout, tmp_path, mismatch):
    _, params = layout
    ssh_root = tmp_path / 'synthetic-scoped-ssh'
    ssh_root.mkdir(mode=0o700)
    ssh = EphemeralSSHFiles(ssh_root / 'ssh_config', ssh_root / 'known_hosts', ssh_root / 'inventory.ini')
    aliases = ('kaori-1', 'kaori-2', 'kaori-3')
    keys = tuple(ssh_root / (alias + '.key') for alias in aliases)
    for path in (ssh.config, ssh.known_hosts, ssh.inventory, *keys):
        path.write_bytes(b'fixture only\n')
        path.chmod(0o600)
    ssh.inventory.write_text('[kaori_remote_pilot]\n' + '\n'.join(aliases) + '\n', encoding='ascii')
    if mismatch == 'inventory':
        ssh.inventory.write_text('[kaori_remote_pilot]\nkaori-1\nkaori-2\nkaori-4\n', encoding='ascii')
    elif mismatch == 'extra_key':
        path = ssh_root / 'kaori-4.key'
        path.touch(mode=0o600)
    elif mismatch == 'missing_key':
        keys[2].unlink()
    else:
        keys[2].chmod(0o644)
    with inputs.stage_provision_runner_inputs(**params) as staged, pytest.raises(AutomationPilotDenied):
        inputs.build_staged_provision_environment(staged, ssh=ssh)


def test_pinned_runner_initialization_is_inert_and_rejects_ambient_environment(layout, tmp_path, monkeypatch):
    pytest.importorskip('ansible_runner.interface')
    _, params = layout
    ssh_root = tmp_path / 'synthetic-runner-ssh'
    ssh_root.mkdir(mode=0o700)
    ssh = EphemeralSSHFiles(ssh_root / 'ssh_config', ssh_root / 'known_hosts', ssh_root / 'inventory.ini')
    aliases = ('kaori-1', 'kaori-2', 'kaori-3')
    for path in (ssh.config, ssh.known_hosts, ssh.inventory, *(ssh_root / (alias + '.key') for alias in aliases)):
        path.touch(mode=0o600)
    ssh.inventory.write_text('[kaori_remote_pilot]\n' + '\n'.join(aliases) + '\n', encoding='ascii')

    def cancelled():
        return False

    def discard(_event):
        return False

    with inputs.stage_provision_runner_inputs(**params) as staged:
        expected = dict(inputs.build_staged_provision_environment(staged, ssh=ssh))
        for key in tuple(os.environ):
            monkeypatch.delenv(key)
        for key, value in expected.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setenv('SSH_AUTH_SOCK', '/untrusted/agent')
        with pytest.raises(AutomationPilotDenied):
            inputs._initialize_staged_provision_runner(
                staged, snapshot=params['snapshot'], ssh=ssh, on_event=discard, cancel=cancelled
            )
        monkeypatch.delenv('SSH_AUTH_SOCK')
        runner = inputs._initialize_staged_provision_runner(
            staged, snapshot=params['snapshot'], ssh=ssh, on_event=discard, cancel=cancelled
        )
        assert runner.status == 'unstarted'
        assert runner.config.cwd == str(params['snapshot'])
        command = runner.config.command
        assert command[0] == 'ansible-playbook'
        assert command[-1] == 'cluster.yml'
        assert command[command.index('--limit') + 1] == 'k8s_cluster'
        assert command[command.index('-i') + 1] == str(staged.inventory)
        assert runner.config.job_timeout == 3600
        assert runner.config.idle_timeout == 600
        assert runner.config.fact_cache_type == 'memory'
        assert 'ANSIBLE_CACHE_PLUGIN_CONNECTION' not in runner.config.env
        assert all(runner.config.env[key] == value for key, value in expected.items())
        assert 'SSH_AUTH_SOCK' not in runner.config.env
