"""Exact plain command vectors; no actual Docker or live roles."""

import pytest

from tests.unit.test_managed_ssh_evidence_plan import PROJECT


def test_role_mounts_are_exclusive_and_daemon_logs_disabled(tmp_path):
    from scripts.devcontainer.managed_ssh_evidence_commands import ManagedSSHCommands

    receipt = tmp_path / (
        'local-ssh-enrollment-'
        + 'a' * 8
        + '-'
        + 'a' * 4
        + '-'
        + '4'
        + 'a' * 3
        + '-'
        + '8'
        + 'a' * 3
        + '-'
        + 'a' * 12
        + '-'
        + 'b' * 64
        + '.verified'
    )
    receipt.write_bytes(b'synthetic receipt')
    receipt.chmod(0o600)
    commands = ManagedSSHCommands(PROJECT, 'sha256:' + 'c' * 64, 'd' * 64, receipt)
    sign = commands.role('sign')
    inspect = commands.role('inspect')
    for purpose, args in [('sign', sign), ('inspect', inspect)]:
        assert args[args.index('--log-driver') + 1] == 'none'
        assert args[args.index('--label') + 1] == 'com.docker.compose.service=managed-ssh-native-isolated'
        assert args[args.index('--user') + 1] == '1000:1000'
        assert args[args.index('--network') + 1] == PROJECT + '_default'
        assert '--read-only' in args and '--tty' not in args
        mounts = [args[i + 1] for i, x in enumerate(args) if x == '--mount']
        assert len(mounts) == 4
        role_mounts = [m for m in mounts if 'managed-ssh-roles' in m]
        assert len(role_mounts) == 1
        assert f'/managed-ssh-roles/{"d" * 64}/{purpose}/identity.pem' in role_mounts[0]
        assert 'readonly' in role_mounts[0]
        assert all('readonly' in m for m in mounts)
        assert all('docker.sock' not in m for m in mounts)
        assert args[-2:] == ['login', purpose]
    assert sign != inspect
    producer = commands.producer()
    producer_mounts = [producer[i + 1] for i, x in enumerate(producer) if x == '--mount']
    assert len(producer_mounts) == 3
    assert not any('managed-ssh-roles' in m for m in producer_mounts)
    cleanup = commands.role('sign', operation='retire')
    assert not any('managed-ssh-roles' in arg for arg in cleanup)
    assert cleanup[-2:] == ['retire', 'sign']
    for operation, uid in (('qualify', '1000:1000'), ('install', '0:0')):
        args = commands.public(operation)
        warm = commands.public(operation, warm=True)
        assert [item for item in warm if item != 'KAORI_MANAGED_SSH_PREWARM=1'].count('--env') == args.count(
            '--env'
        ) + 1
        assert warm[warm.index('--network') + 1] == 'none'
        assert [warm[i + 1] for i, v in enumerate(warm) if v == '--mount'] == [
            args[i + 1] for i, v in enumerate(args) if v == '--mount'
        ]
        assert args[args.index('--user') + 1] == uid
        assert args[args.index('--network') + 1] == 'none'
        assert args[args.index('--log-driver') + 1] == 'none'
        mounts = [args[i + 1] for i, item in enumerate(args) if item == '--mount']
        assert len(mounts) == 2
        assert not any('managed-ssh-roles' in mount or 'operator-ca' in mount for mount in mounts)
        if operation == 'qualify':
            assert all('readonly' in mount for mount in mounts)
            assert any('/run/kaori/ssh-evidence/' in mount for mount in mounts)
        else:
            assert len([mount for mount in mounts if 'readonly' not in mount]) == 1
            assert any('target=/issuer-install' in mount for mount in mounts)
        assert args[-1] == operation
    with pytest.raises(ValueError, match='Managed SSH'):
        commands.public('status', warm=True)
    root = commands.installer('root')
    prepared = commands.installer('prepare')
    for args in (root, prepared, commands.installer('health', 'sign'), commands.installer('health', 'inspect')):
        assert args[args.index('--network') + 1] == 'none'
        assert args[args.index('--user') + 1] == '1000:1000'
        assert args[args.index('--log-driver') + 1] == 'none'
    root_mounts = [root[i + 1] for i, arg in enumerate(root) if arg == '--mount']
    assert len(root_mounts) == 1 and 'target=/run/kaori/managed-ssh-install' in root_mounts[0]
    prepare_mounts = [prepared[i + 1] for i, arg in enumerate(prepared) if arg == '--mount']
    assert len(prepare_mounts) == 3 and len([m for m in prepare_mounts if 'readonly' not in m]) == 1
    assert 'volume-subpath=' + PROJECT + '/managed-ssh-roles' in prepare_mounts[0]
    for purpose in ('sign', 'inspect'):
        args = commands.installer('health', purpose)
        mounts = [args[i + 1] for i, arg in enumerate(args) if arg == '--mount']
        assert len(mounts) == 1 and f'/{purpose}/identity.pem' in mounts[0] and 'readonly' in mounts[0]
    with pytest.raises(Exception, match='Managed SSH'):
        commands.installer('health', 'root')
    with pytest.raises(Exception, match='Managed SSH'):
        commands.public('sign')
    with pytest.raises(Exception, match='Managed SSH'):
        commands.role('root')


@pytest.mark.parametrize('bad', ['image', 'project', 'fingerprint', 'receipt', 'mode', 'symlink'])
def test_refuses_unbound_arguments(tmp_path, bad):
    from scripts.devcontainer.managed_ssh_evidence_commands import ManagedSSHCommands

    receipt = tmp_path / (
        'local-ssh-enrollment-'
        + 'a' * 8
        + '-'
        + 'a' * 4
        + '-'
        + '4'
        + 'a' * 3
        + '-'
        + '8'
        + 'a' * 3
        + '-'
        + 'a' * 12
        + '-'
        + 'b' * 64
        + '.verified'
    )
    receipt.write_bytes(b'synthetic')
    receipt.chmod(0o600)
    project, image, fingerprint = PROJECT, 'sha256:' + 'c' * 64, 'd' * 64
    if bad == 'image':
        image = 'latest'
    if bad == 'project':
        project = 'other'
    if bad == 'fingerprint':
        fingerprint = '../other'
    if bad == 'receipt':
        receipt = tmp_path / 'bad'
    if bad == 'mode':
        receipt.chmod(0o644)
    if bad == 'symlink':
        receipt.unlink()
        receipt.symlink_to(tmp_path / 'other')
    with pytest.raises(Exception, match='Managed SSH'):
        ManagedSSHCommands(project, image, fingerprint, receipt).role('inspect')
