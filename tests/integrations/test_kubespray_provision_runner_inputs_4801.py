"""Staged apply files stay private, inert, and confined to their own lifetime."""

import json
import stat
from dataclasses import replace

import pytest

from app.infrastructure_automation.ephemeral_ssh import EphemeralSSHFiles
from app.infrastructure_automation.kubernetes import provision_runner_inputs as inputs
from app.infrastructure_automation.kubernetes.provision_runtime_guard import build_provision_environment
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
    for path in (ssh.config, ssh.known_hosts, ssh.inventory):
        path.write_bytes(b'fixture only\n')
        path.chmod(0o600)
    with inputs.stage_provision_runner_inputs(**params) as staged:
        root = staged.inventory.parent
        env = dict(build_provision_environment(root, ssh))
        assert env['HOME'] == str(root / 'home')
        assert env['ANSIBLE_LOCAL_TEMP'] == str(root / 'local')
        assert env['TMPDIR'] == str(root / 'tmp')
        assert env['ANSIBLE_SSH_ARGS'] == ssh.ssh_args
        assert 'SSH_AUTH_SOCK' not in env
        assert 'StrictHostKeyChecking=no' not in env['ANSIBLE_SSH_ARGS']
        assert staged.execution_authorized is False
    assert not root.exists()
