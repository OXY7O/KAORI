"""Check the apply child environment and bounded cancellation before network."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation.ephemeral_ssh import EphemeralSSHFiles
from app.infrastructure_automation.kubernetes import provision_runtime_guard as service
from app.infrastructure_automation.source import AutomationPilotDenied

_START = datetime(2026, 12, 14, 8, tzinfo=UTC)


def test_replacement_env_accepts_only_private_pinned_paths(tmp_path, monkeypatch):
    root = tmp_path / 'apply'
    ssh_root = tmp_path / 'ssh'
    for path in (root, ssh_root, root / 'home', root / 'local', root / 'tmp'):
        path.mkdir(mode=0o700)
    config = root / 'ansible.cfg'
    ssh = EphemeralSSHFiles(ssh_root / 'ssh_config', ssh_root / 'known_hosts', ssh_root / 'inventory.ini')
    for path in (config, ssh.config, ssh.known_hosts, ssh.inventory):
        path.touch(mode=0o600)
    for key in ('ANSIBLE_ROLES_PATH', 'SSH_AUTH_SOCK', 'AWS_SECRET_ACCESS_KEY', 'ANSIBLE_SSH_ARGS'):
        monkeypatch.setenv(key, 'ambient')
    env = dict(service.build_provision_environment(root, ssh))
    assert set(env) == {
        'PATH',
        'HOME',
        'LANG',
        'TMPDIR',
        'ANSIBLE_CONFIG',
        'ANSIBLE_LOCAL_TEMP',
        'ANSIBLE_HOST_KEY_CHECKING',
        'ANSIBLE_SSH_ARGS',
        'ANSIBLE_SSH_COMMON_ARGS',
        'ANSIBLE_SSH_EXTRA_ARGS',
        'ANSIBLE_SSH_USETTY',
        'ANSIBLE_PIPELINING',
        'ANSIBLE_RETRY_FILES_ENABLED',
    }
    assert env['ANSIBLE_CONFIG'] == str(config)
    assert env['ANSIBLE_SSH_ARGS'] == ssh.ssh_args
    assert env['ANSIBLE_HOST_KEY_CHECKING'] == 'True'
    assert env['ANSIBLE_SSH_USETTY'] == env['ANSIBLE_PIPELINING'] == 'False'
    config.unlink()
    config.symlink_to(ssh.config)
    with pytest.raises(AutomationPilotDenied):
        service.build_provision_environment(root, ssh)


def test_cancellation_uses_monotonic_bound_even_if_wall_clock_rewinds(monkeypatch):
    clock = SimpleNamespace(wall=_START, elapsed=100.0)
    monkeypatch.setattr(service, '_utc_now', lambda: clock.wall)
    monkeypatch.setattr(service, 'monotonic', lambda: clock.elapsed)
    stop = service.provision_cancel_guard(expires_at=_START + timedelta(seconds=10), still_current=lambda: True)
    assert stop() is False
    clock.wall -= timedelta(hours=1)
    clock.elapsed += 10
    assert stop() is True


def test_slow_or_revoked_authority_cannot_restart_or_extend_run(monkeypatch):
    clock = SimpleNamespace(elapsed=100.0)
    monkeypatch.setattr(service, '_utc_now', lambda: _START)
    monkeypatch.setattr(service, 'monotonic', lambda: clock.elapsed)
    active = iter((False, True))
    stop = service.provision_cancel_guard(expires_at=_START + timedelta(hours=3), still_current=lambda: next(active))
    assert stop() is True
    assert stop() is True

    def slow():
        clock.elapsed += 3600
        return True

    stop = service.provision_cancel_guard(expires_at=_START + timedelta(hours=3), still_current=slow)
    assert stop() is True
    with pytest.raises(AutomationPilotDenied):
        service.provision_cancel_guard(expires_at=_START, still_current=lambda: True)
