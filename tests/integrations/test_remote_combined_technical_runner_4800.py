"""Fixed v4 native Runner inputs and transport refusal; no host access."""

from dataclasses import replace

import pytest
from test_remote_combined_technical_result_4800 import _binding
from test_remote_combined_technical_stream_4800 import _combined
from test_remote_runner_inputs_5509 import _file
from test_remote_technical_signed_handoff_4800 import _TARGETS

from app.infrastructure_automation import remote_combined_technical_runner as service
from app.infrastructure_automation import remote_combined_technical_source as source
from app.infrastructure_automation.ephemeral_ssh import EphemeralSSHFiles
from app.infrastructure_automation.remote_preflight_source import _raw_blob
from app.infrastructure_automation.remote_runner_execution import NativeRunnerOutcome
from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def artifacts(tmp_path, monkeypatch):
    root = tmp_path / 'source'
    root.mkdir(mode=0o700)
    pins = {}
    for name in source._EXPECTED_BLOBS:
        path = root / name
        _file(path, b'fixture')
        pins[name] = _raw_blob(b'fixture')
        for parent in path.parents:
            if parent == root:
                break
            parent.chmod(0o700)
    monkeypatch.setattr(service, '_EXPECTED_BLOBS', pins)
    monkeypatch.setattr(source, '_EXPECTED_BLOBS', pins)
    tmpfs = tmp_path / 'tmpfs'
    tmpfs.mkdir(mode=0o700)
    monkeypatch.setattr(service, '_worker_tmpfs_root', lambda: tmpfs)
    sshroot = tmpfs / 'ssh'
    sshroot.mkdir(mode=0o700)
    for f in ('ssh_config', 'known_hosts', 'kaori-1.key', 'kaori-2.key', 'kaori-3.key'):
        _file(sshroot / f, b'fixture-not-credential')
    inv = sshroot / 'inventory.ini'
    _file(inv, b'[kaori_technical_pilot]\nkaori-1\nkaori-2\nkaori-3\n')
    profile, policy = source.combined_technical_source_policy_blobs()
    snapshot = source.CombinedTechnicalSourceSnapshot(
        root,
        source.CombinedTechnicalSourceReview(
            source.TECHNICAL_CANDIDATE_SHA, source.combined_technical_source_fingerprint(), policy, profile
        ),
    )
    binding = replace(_binding(), source_review_fingerprint=source.combined_technical_source_fingerprint())
    # Binding's module imports the same dynamic pin-fingerprint function.
    ssh = service.CombinedEphemeralSSHFiles(
        sshroot / 'ssh_config', sshroot / 'known_hosts', inv, binding.statement()['parameter_fingerprint']
    )
    return snapshot, ssh, binding


def test_fixed_v4_runner_source_inventory_and_replacement_environment(artifacts, monkeypatch):
    snapshot, ssh, binding = artifacts
    monkeypatch.setenv('FIXTURE_TOKEN', 'secret')
    with service.prepare_combined_runner_inputs(snapshot, ssh, _TARGETS, binding=binding) as prepared:
        assert prepared.playbook == 'linux_technical_preflight_combined.yml'
        assert prepared.limit == 'kaori_technical_pilot'
        assert prepared.inventory == ssh.inventory
        assert 'FIXTURE_TOKEN' not in dict(prepared.replacement_environment)
        assert prepared.execution_authorized is False
        calls = []
        monkeypatch.setattr(service, '_run_supervised_native', lambda run: run())

        def native(**kwargs):
            calls.append((kwargs['playbook'], kwargs['limit']))
            for event in _combined():
                kwargs['on_event'](event)
            return NativeRunnerOutcome('successful', 0)

        monkeypatch.setattr(service, '_run_prepared_native', native)
        result = service.collect_supervised_combined_native(
            prepared, binding=binding, targets=_TARGETS, current=lambda: True, deadline_current=lambda: True
        )
        assert len(result.hosts) == 3 and result.full_preflight_verified is False
        assert calls == [('linux_technical_preflight_combined.yml', 'kaori_technical_pilot')]
        assert prepared.private_data_dir.exists()
    assert not prepared.private_data_dir.exists()


@pytest.mark.parametrize('drift', ['old_type', 'old_group', 'source', 'extra', 'wrong_binding', 'foreign_inventory'])
def test_old_facts_inputs_or_drift_refused(artifacts, drift):
    snapshot, ssh, binding = artifacts
    if drift == 'old_type':
        ssh = EphemeralSSHFiles(ssh.config, ssh.known_hosts, ssh.inventory)
    elif drift == 'old_group':
        ssh.inventory.write_bytes(b'[kaori_remote_pilot]\nkaori-1\nkaori-2\nkaori-3\n')
    elif drift == 'source':
        (snapshot.root / source.TECHNICAL_PLAYBOOK).write_bytes(b'changed')
    elif drift == 'extra':
        _file(snapshot.root / 'extra', b'fixture')
    elif drift == 'wrong_binding':
        binding = replace(binding, attempt_nonce='f' * 64)
    elif drift == 'foreign_inventory':
        ssh.inventory.write_bytes(b'[kaori_technical_pilot]\nkaori-1 ansible_connection=local\n')
    with pytest.raises(AutomationPilotDenied):
        with service.prepare_combined_runner_inputs(snapshot, ssh, _TARGETS, binding=binding):
            pytest.fail('unqualified source or material reached native inputs')


def test_worker_refuses_incomplete_or_revoked_native_stream(artifacts, monkeypatch):
    snapshot, ssh, binding = artifacts
    with service.prepare_combined_runner_inputs(snapshot, ssh, _TARGETS, binding=binding) as prepared:
        monkeypatch.setattr(service, '_run_supervised_native', lambda run: run())
        monkeypatch.setattr(service, '_run_prepared_native', lambda **kwargs: NativeRunnerOutcome('successful', 0))
        with pytest.raises(AutomationPilotDenied):
            service.collect_supervised_combined_native(
                prepared, binding=binding, targets=_TARGETS, current=lambda: True, deadline_current=lambda: True
            )
        with pytest.raises(AutomationPilotDenied):
            service.collect_supervised_combined_native(
                prepared, binding=binding, targets=_TARGETS, current=lambda: False, deadline_current=lambda: True
            )
