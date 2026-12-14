"""Branch-only Linux qualification for synthetic local apply, never Kubespray provisioning."""

from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from app.infrastructure_automation.kubernetes.provision_apply_outcome import ProvisionApplyOutcomeStream
from app.infrastructure_automation.kubernetes.provision_runner_inputs import stage_provision_runner_inputs
from app.infrastructure_automation.kubernetes.provision_runner_profile import require_effective_provision_settings
from app.infrastructure_automation.kubernetes.verification import ExpectedPilotNode
from app.infrastructure_automation.remote_execution_watchdog import _run_isolated_watchdog
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_runner_execution import NativeRunnerOutcome, _run_supervised_native


def _synthetic_apply() -> int:
    from ansible_runner.interface import init_runner

    assert version('ansible-runner') == '2.4.3'
    assert version('ansible-core') == '2.19.15'
    with TemporaryDirectory(prefix='kaori-synthetic-apply-', dir='/tmp') as directory:
        root = Path(directory)
        source = root / 'source'
        source.mkdir()
        for part in ('roles', 'library'):
            (source / part).mkdir()
        (source / 'cluster.yml').write_text(
            '---\n'
            '- hosts: k8s_cluster\n'
            '  connection: local\n'
            '  become: false\n'
            '  gather_facts: false\n'
            '  vars:\n'
            '    ansible_remote_tmp: "{{ playbook_dir }}/.synthetic-tmp"\n'
            '  tasks:\n'
            '    - name: Write a disposable marker\n'
            '      ansible.builtin.copy:\n'
            '        content: synthetic\n'
            '        dest: "{{ playbook_dir }}/{{ inventory_hostname }}.marker"\n'
            "        mode: '0600'\n",
            encoding='ascii',
        )
        targets = tuple(
            RemoteFactsTarget(f'kaori-{i}', f'00000000-0000-4000-8000-{i:012d}', role)
            for i, role in enumerate(('control_plane', 'worker', 'worker'), 1)
        )
        nodes = tuple(
            ExpectedPilotNode(t.asset_id, f'lab-node-{i}', f'172.19.30.{i}', t.role) for i, t in enumerate(targets, 1)
        )
        with stage_provision_runner_inputs(
            snapshot=source, targets=targets, nodes=nodes, pod_cidr='10.233.64.0/18', service_cidr='10.233.0.0/18'
        ) as staged:
            assert staged.execution_authorized is False
            private = staged.inventory.parent

            recap = ProvisionApplyOutcomeStream(tuple(target.alias for target in targets))

            def run() -> NativeRunnerOutcome:
                runner = init_runner(
                    private_data_dir=str(private),
                    project_dir=str(source),
                    playbook=staged.profile.playbook,
                    inventory=str(staged.inventory),
                    limit=staged.profile.limit,
                    ident='synthetic-apply',
                    quiet=True,
                    suppress_env_files=True,
                    envvars={'ANSIBLE_CONFIG': str(staged.profile.config)},
                    event_handler=recap.event_handler,
                )
                require_effective_provision_settings(runner.config)
                runner.run()
                return NativeRunnerOutcome(runner.status, runner.rc)

            outcome = _run_supervised_native(run)
            assert outcome == NativeRunnerOutcome('successful', 0)
            summary = recap.finish(status=outcome.status, rc=outcome.rc)
            assert summary is not None and summary.completed_hosts == 3
            assert not summary.cluster_verified and not summary.remote_cessation_verified
            assert not list((private / 'artifacts' / 'synthetic-apply' / 'job_events').glob('*.json'))
            markers = {file.stem: file.read_text(encoding='ascii') for file in source.glob('*.marker')}
            assert markers == {target.alias: 'synthetic' for target in targets}
        assert not private.exists()
    print('supervised-native-apply-recap-qualified', flush=True)
    return 0


def run_probe() -> None:
    _run_isolated_watchdog(_synthetic_apply)
