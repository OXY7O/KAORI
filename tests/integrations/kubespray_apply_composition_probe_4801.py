"""QA-only composition against synthetic local targets in a disposable namespace."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from app.infrastructure_automation.ephemeral_ssh import EphemeralSSHFiles
from app.infrastructure_automation.kubernetes.provision_apply_outcome import ProvisionApplyOutcomeStream
from app.infrastructure_automation.kubernetes.provision_runner_inputs import (
    _initialize_staged_provision_runner,
    build_staged_provision_environment,
    stage_provision_runner_inputs,
)
from app.infrastructure_automation.kubernetes.provision_watchdog import _run_provision_watchdog
from app.infrastructure_automation.kubernetes.verification import ExpectedPilotNode
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_runner_execution import NativeRunnerOutcome, _run_supervised_native


def _compose(scenario: str) -> int:
    assert scenario in ('success', 'negative')
    with TemporaryDirectory(prefix='kaori-composed-apply-', dir='/dev/shm') as directory:
        work = Path(directory)
        source = work / 'source'
        source.mkdir()
        for part in ('roles', 'library'):
            (source / part).mkdir()
        payload = (
            '---\n'
            '- hosts: k8s_cluster\n'
            '  connection: local\n'
            '  become: false\n'
            '  gather_facts: false\n'
            '  tasks:\n'
            '    - name: Record synthetic success\n'
            '      ansible.builtin.debug:\n'
            '        msg: synthetic only\n'
        )
        if scenario == 'negative':
            payload += (
                '    - name: Record an expected partial failure\n'
                '      ansible.builtin.fail:\n'
                '        msg: synthetic failure only\n'
                "      when: inventory_hostname == 'kaori-3'\n"
            )
        (source / 'cluster.yml').write_text(payload, encoding='ascii')
        targets = tuple(
            RemoteFactsTarget(f'kaori-{i}', f'00000000-0000-4000-8000-{i:012d}', role)
            for i, role in enumerate(('control_plane', 'worker', 'worker'), 1)
        )
        aliases = tuple(target.alias for target in targets)
        nodes = tuple(
            ExpectedPilotNode(t.asset_id, f'lab-node-{i}', f'172.19.30.{i}', t.role) for i, t in enumerate(targets, 1)
        )
        ssh_root = work / 'ssh-fixture'
        ssh_root.mkdir(mode=0o700)
        ssh = EphemeralSSHFiles(ssh_root / 'ssh_config', ssh_root / 'known_hosts', ssh_root / 'inventory.ini')
        for path in (ssh.config, ssh.known_hosts, ssh.inventory, *(ssh_root / (a + '.key') for a in aliases)):
            path.write_bytes(b'non-credential fixture only\n')
            path.chmod(0o600)
        ssh.inventory.write_text('[kaori_remote_pilot]\n' + '\n'.join(aliases) + '\n', encoding='ascii')

        with stage_provision_runner_inputs(
            snapshot=source, targets=targets, nodes=nodes, pod_cidr='10.233.64.0/18', service_cidr='10.233.0.0/18'
        ) as staged:
            assert staged.execution_authorized is False
            replacement = build_staged_provision_environment(staged, ssh=ssh)
            os.environ.clear()
            os.environ.update(replacement)
            assert Path('/usr/local/bin/ansible-playbook').is_file()
            recap = ProvisionApplyOutcomeStream(aliases)

            def cancelled() -> bool:
                return False

            def run() -> NativeRunnerOutcome:
                runner = _initialize_staged_provision_runner(
                    staged, snapshot=source, ssh=ssh, on_event=recap.event_handler, cancel=cancelled
                )
                print(f'composed_{scenario}_initialized', flush=True)
                runner.run()
                return NativeRunnerOutcome(runner.status, runner.rc)

            outcome = _run_supervised_native(run)
            result = recap.finish(status=outcome.status, rc=outcome.rc)
            if scenario == 'success':
                assert outcome == NativeRunnerOutcome('successful', 0)
                assert result is not None and result.completed_hosts == 3
                assert not result.cluster_verified and not result.remote_cessation_verified
            else:
                assert outcome == NativeRunnerOutcome('failed', 2)
                assert result is None
            private = staged.inventory.parent
            artifacts = private / 'artifacts' / 'native-kubespray-apply'
            assert not list((artifacts / 'job_events').glob('*.json'))
            assert not (artifacts / 'stdout').exists() and not (artifacts / 'stderr').exists()
        assert not private.exists()
    print(f'composed_{scenario}_qualified', flush=True)
    return 0


def run_probe(scenario: str) -> None:
    _run_provision_watchdog(lambda: _compose(scenario), expires_at=datetime.now(UTC) + timedelta(seconds=45))
