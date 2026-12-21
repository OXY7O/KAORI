"""Exercise the actual fixed Runner call with a fake Runner; no SSH or transport."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.infrastructure_automation.ephemeral_ssh import EphemeralSSHFiles
from app.infrastructure_automation.kubernetes import provision_native_execution as service
from app.infrastructure_automation.kubernetes.provision_admission_readback import ProvisionAdmissionReadback
from app.infrastructure_automation.kubernetes.provision_launch_coordinator import CommittedProvisionEvidence
from app.infrastructure_automation.kubernetes.provision_runner_inputs import StagedProvisionRunnerInputs
from app.infrastructure_automation.kubernetes.provision_runner_profile import ProvisionRunnerProfile
from app.infrastructure_automation.kubernetes.provision_source import ProvisionSourceCandidate
from app.infrastructure_automation.kubernetes.provision_worker_prepare import PreparedProvisionWorker


@pytest.mark.parametrize('case', (
    'success', 'ambient', 'no_admission', 'expired', 'settings', 'rc', 'missing_host', 'cancel', 'exception',
))
def test_native_apply_uses_fixed_playbook_and_never_claims_cluster_ready(tmp_path, monkeypatch, case):
    calls = []
    cancelled = False
    prepared = PreparedProvisionWorker(
        tmp_path / 'source', CommittedProvisionEvidence(object(), object(), object()), lambda: cancelled,
    )
    root = tmp_path / 'private'
    aliases = ('kaori-1', 'kaori-2', 'kaori-3')
    staged = StagedProvisionRunnerInputs(
        root / 'inventory.yaml', ProvisionRunnerProfile(root / 'ansible.cfg', root / 'env/settings'), aliases,
    )
    ssh = EphemeralSSHFiles(root / 'ssh_config', root / 'known_hosts', root / 'inventory.ini')
    source = ProvisionSourceCandidate('a' * 40, 'b' * 64, 'c' * 40, 'd' * 40)
    monkeypatch.setattr(service.os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(service, 'version', lambda package: {'ansible-core': '2.19.15', 'ansible-runner': '2.4.3'}[package])
    environment = tuple(sorted(service.os.environ.items()))
    if case == 'ambient':
        environment = (('PATH', '/fixture'),)
    monkeypatch.setattr(service, 'build_staged_provision_environment', lambda *args, **kw: environment)
    admission = ProvisionAdmissionReadback(
        'e' * 64, datetime.now(UTC) + timedelta(seconds=-1 if case == 'expired' else 60),
    )
    monkeypatch.setattr(
        service, '_read_canonical_provision_admission', lambda *args, **kw: None if case == 'no_admission' else admission,
    )
    monkeypatch.setattr(service, '_run_supervised_native', lambda run: run())

    def init_runner(**kwargs):
        calls.append('init')
        assert kwargs['project_dir'] == str(prepared.snapshot)
        assert kwargs['private_data_dir'] == str(root)
        assert kwargs['inventory'] == str(staged.inventory)
        assert kwargs['playbook'] == 'cluster.yml'
        assert kwargs['limit'] == 'k8s_cluster'
        assert kwargs['quiet'] is True
        assert kwargs['suppress_env_files'] is True
        assert kwargs['settings'] == dict(service._SETTINGS)

        def run():
            nonlocal cancelled
            calls.append('run')
            if case == 'exception':
                raise RuntimeError('synthetic runner failure')
            hosts = aliases[:2] if case == 'missing_host' else aliases
            stats = {host: 1 for host in hosts}
            assert kwargs['event_handler']({
                'event': 'playbook_on_stats',
                'event_data': {'processed': stats, 'ok': stats, 'changed': {}, 'failures': {}, 'dark': {}},
            }) is False
            if case == 'cancel':
                cancelled = True
                assert kwargs['cancel_callback']()

        settings = dict(service._SETTINGS)
        if case == 'settings':
            settings['suppress_output_file'] = False
        return SimpleNamespace(
            config=SimpleNamespace(**settings), run=run, status='successful', rc=1 if case == 'rc' else 0,
        )

    monkeypatch.setattr(service, 'import_module', lambda _: SimpleNamespace(init_runner=init_runner))
    result = service._run_provision_native(
        prepared=prepared, staged=staged, ssh=ssh, task_id='fixture-delivery', provision_source=source,
    )
    if case == 'success':
        assert result is not None
        assert result.completed_hosts == 3
        assert result.cluster_verified is False
        assert result.remote_cessation_verified is False
        assert calls == ['init', 'run']
    else:
        assert result is None
        if case in ('ambient', 'no_admission', 'expired'):
            assert calls == []
        elif case == 'settings':
            assert calls == ['init']
        else:
            assert calls == ['init', 'run']
