"""The apply Runner preparation profile is bounded and contains no transport."""

import json
from configparser import ConfigParser
from types import SimpleNamespace

import pytest

from app.infrastructure_automation.kubernetes import provision_runner_profile as service
from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def candidate(tmp_path):
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    snapshot = tmp_path / 'snapshot'
    snapshot.mkdir()
    (snapshot / 'roles').mkdir()
    (snapshot / 'library').mkdir()
    (snapshot / 'ansible.cfg').write_text('[defaults]\nhost_key_checking=False\n')
    return private, snapshot


def test_apply_profile_has_fixed_private_output_and_requires_explicit_ssh(candidate):
    private, snapshot = candidate
    profile = service.write_provision_runner_profile(private, snapshot)
    assert profile.playbook == 'cluster.yml'
    assert profile.limit == 'k8s_cluster'
    assert profile.execution_authorized is False
    assert json.loads(profile.settings.read_text()) == {
        'suppress_output_file': True,
        'suppress_ansible_output': True,
        'job_timeout': 3600,
        'idle_timeout': 600,
    }
    assert profile.settings.stat().st_mode & 0o777 == 0o600
    assert profile.config.stat().st_mode & 0o777 == 0o600
    cfg = ConfigParser()
    cfg.read(profile.config)
    assert cfg['defaults'].getboolean('host_key_checking')
    assert cfg['defaults']['fact_caching'] == 'memory'
    assert cfg['defaults']['roles_path'] == str(snapshot / 'roles')
    assert cfg['ssh_connection']['ssh_args'] == '-o ProxyCommand=/bin/false'
    assert cfg['inventory']['enable_plugins'] == 'yaml'
    assert cfg['privilege_escalation'].getboolean('become')
    assert cfg['privilege_escalation']['become_method'] == 'sudo'


def test_apply_profile_rejects_path_injection_and_symlink_substitution(candidate):
    private, snapshot = candidate
    unsafe = snapshot.with_name('unsafe:roles')
    snapshot.rename(unsafe)
    with pytest.raises(AutomationPilotDenied):
        service.write_provision_runner_profile(private, unsafe)
    assert list(private.iterdir()) == []
    unsafe.rename(snapshot)
    path = private / 'ansible.cfg'
    path.symlink_to(snapshot / 'ansible.cfg')
    with pytest.raises(AutomationPilotDenied):
        service.write_provision_runner_profile(private, snapshot)
    assert path.is_symlink()


def test_effective_provision_settings_require_strict_types_and_caps(candidate):
    root, snapshot = candidate
    profile = service.write_provision_runner_profile(root, snapshot)
    exact = json.loads(profile.settings.read_bytes())
    service.require_effective_provision_settings(SimpleNamespace(**exact))
    for bad in ({'job_timeout': 60}, {'idle_timeout': 600.0}, {'suppress_output_file': 1}):
        with pytest.raises(AutomationPilotDenied):
            service.require_effective_provision_settings(SimpleNamespace(**(exact | bad)))
