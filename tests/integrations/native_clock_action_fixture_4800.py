"""Actual pinned Runner/action bracket with three local synthetic assets.

Run in the disposable EE with network disabled. No target or authority action.
The host mode uses actual synchronized reference capture outside the worker
container. The three target aliases remain local synthetic fixture assets.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import time
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

ALIASES = ('kaori-1', 'kaori-2', 'kaori-3')
PLAY = """---
- name: Bounded clock action fixture
  hosts: kaori_technical_pilot
  connection: local
  gather_facts: false
  strategy: linear
  serial: 1
  become: false
  vars:
    ansible_python_interpreter: "{{ ansible_playbook_python }}"
  tasks:
    - name: Collect fixture observation
      kaori_technical_observations:
"""
MODULE = """#!/usr/bin/python
import time
from ansible.module_utils.basic import AnsibleModule
module = AnsibleModule(argument_spec={}, supports_check_mode=True)
module.exit_json(changed=False, fixture_epoch_ns=time.time_ns())
"""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode('ascii') + b'\n'


def run(*, external=False, refuse=False):
    from app.infrastructure_automation.remote_runner_execution import _run_prepared_native, _run_supervised_native
    from app.infrastructure_automation.remote_runner_settings import write_remote_runner_settings
    from app.infrastructure_automation.source import AutomationPilotDenied
    from scripts.devcontainer.combined_clock_boundary import ClockBoundaryRelay, prepare_clock_action

    assert os.geteuid() != 0
    assert version('ansible-core') == '2.19.15' and version('ansible-runner') == '2.4.3'
    with TemporaryDirectory(prefix='kaori-clock-fixture-', dir='/dev/shm') as name:
        root = Path(name)
        root.chmod(0o700)
        project = root / 'project'
        project.mkdir()
        (project / 'library').mkdir()
        (project / 'library' / 'kaori_technical_observations.py').write_text(MODULE)
        play = project / 'fixture.yml'
        play.write_text(PLAY)
        inventory = root / 'hosts'
        inventory.write_text('[kaori_technical_pilot]\n' + '\n'.join(ALIASES) + '\n')
        write_remote_runner_settings(root)
        fixed = prepare_clock_action(root)
        os.environ.clear()
        os.environ.update({'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': name, 'LANG': 'C.UTF-8', **fixed})
        sampled = {}
        observed = {}

        def acknowledge(alias, phase):
            # Deliberately wait before sampling to expose a non-blocking
            # event callback: the module must not execute before this ACK.
            if refuse:
                assert phase == 'begin'
                sampled[(alias, phase)] = time.time_ns()
                return False
            if external:
                frame = {'alias': alias, 'phase': phase}
                sys.stdout.buffer.write(canonical(frame))
                sys.stdout.buffer.flush()
                return sys.stdin.buffer.readline(128) == canonical({**frame, 'status': 'ok'})
            if phase == 'begin':
                time.sleep(0.1)
            sampled[(alias, phase)] = time.time_ns()
            return True

        def event(row):
            data = row.get('event_data', {})
            if row.get('event') == 'runner_on_ok':
                observed[data['host']] = data['res']['fixture_epoch_ns']
            return False

        def native():
            with ClockBoundaryRelay(root, ALIASES, acknowledge):
                return _run_prepared_native(
                    root=root,
                    project=project,
                    inventory=inventory,
                    playbook=play.name,
                    limit='kaori_technical_pilot',
                    on_event=event,
                    cancel=lambda: False,
                )

        if refuse:
            try:
                _run_supervised_native(native)
            except AutomationPilotDenied:
                assert not observed and len(sampled) == 1 and not (root / 'clock.sock').exists()
                print('ACTUAL_PINNED_RUNNER_CLOCK_REFUSAL=PASS; no fixture observation after denied owner boundary')
                return
            raise AssertionError('denied boundary must not produce an observation')
        outcome = _run_supervised_native(native)
        assert outcome.status == 'successful' and outcome.rc == 0
        assert set(observed) == set(ALIASES)
        assert not (root / 'clock.sock').exists()
        if external:
            sys.stdout.buffer.write(canonical({'observed': {a: value // 1_000_000 for a, value in observed.items()}}))
            sys.stdout.buffer.flush()
        else:
            assert len(sampled) == 6
            for alias in ALIASES:
                assert sampled[(alias, 'begin')] <= observed[alias] <= sampled[(alias, 'end')]
                assert sampled[(alias, 'end')] - sampled[(alias, 'begin')] <= 5_000_000_000
            print('ACTUAL_PINNED_RUNNER_CLOCK_BOUNDARY=PASS; 3/3 local fixture observations; network disabled')


def host(image):
    from scripts.devcontainer import combined_linux_native_sources as native

    binding = native.LocalSourceBinding(
        'independent_clock_reference', 'reference', native._machine_fingerprint(), native._implementation_fingerprint()
    )
    capture = native.ReferenceClockCapture(binding, ALIASES)
    capture.arm(binding, ALIASES, 'f' * 64, native.observe_reference_clock(binding))
    repo = Path(__file__).resolve().parents[2]
    name = 'kaori-clock-action-fixture-' + uuid4().hex
    label = 'kaori.qualification=' + name
    with TemporaryDirectory(prefix='kaori-clock-stderr-') as temporary:
        with open(Path(temporary) / 'stderr', 'w+b') as error:
            proc = subprocess.Popen(
                [
                    'docker',
                    'run',
                    '-i',
                    '--rm',
                    '--name',
                    name,
                    '--label',
                    label,
                    '--network',
                    'none',
                    '--user',
                    '1000:1000',
                    '--cap-drop',
                    'ALL',
                    '--security-opt',
                    'no-new-privileges',
                    '--mount',
                    f'type=bind,source={repo},target=/workspace/kaori,readonly',
                    '--workdir',
                    '/workspace/kaori',
                    '--entrypoint',
                    'python',
                    image,
                    '-B',
                    '-m',
                    'tests.integrations.native_clock_action_fixture_4800',
                    '--external-owner',
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=error,
            )
            buffer = bytearray()
            deadline = time.monotonic() + 45

            def read():
                while b'\n' not in buffer:
                    remain = deadline - time.monotonic()
                    if remain <= 0 or not select.select([proc.stdout], [], [], remain)[0]:
                        raise ValueError('fixture timeout')
                    block = os.read(proc.stdout.fileno(), 1024)
                    if not block or len(buffer) + len(block) > 4096:
                        raise ValueError('fixture response unavailable')
                    buffer.extend(block)
                line, _, rest = buffer.partition(b'\n')
                buffer[:] = rest
                frame = json.loads(line)
                if canonical(frame) != line + b'\n':
                    raise ValueError('fixture frame not canonical')
                return frame

            try:
                for alias in ALIASES:
                    for phase in ('begin', 'end'):
                        frame = read()
                        assert frame == {'alias': alias, 'phase': phase}
                        if phase == 'begin':
                            time.sleep(0.1)
                            capture.begin(alias)
                        else:
                            capture.end(alias)
                        proc.stdin.write(canonical({**frame, 'status': 'ok'}))
                        proc.stdin.flush()
                result = read()
                assert set(result) == {'observed'} and set(result['observed']) == set(ALIASES)
                windows = capture.rows('f' * 64)['windows']
                for item in windows:
                    observed = result['observed'][item['asset_id']]
                    assert item['before_epoch_ms'] <= observed <= item['after_epoch_ms']
                proc.stdin.close()
                assert proc.wait(timeout=10) == 0 and not buffer and not proc.stdout.read()
                print(
                    'ACTUAL_OWNER_REFERENCE_RUNNER_BRACKET=PASS; 3/3 real synchronized reference windows around isolated local fixture module; no network'
                )
            finally:
                capture.close()
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
                # Only the unique label of this exact disposable child.
                rows = subprocess.check_output(
                    ['docker', 'ps', '-aq', '--filter', 'label=' + label], text=True
                ).splitlines()
                if rows:
                    assert len(rows) == 1
                    subprocess.run(['docker', 'rm', '-f', rows[0]], check=True, stdout=subprocess.DEVNULL)
                proc.stdout.close()
                proc.stdin.close()
                assert not subprocess.check_output(
                    ['docker', 'ps', '-aq', '--filter', 'label=' + label], text=True
                ).strip()
                print('ACTUAL_OWNER_REFERENCE_RUNNER_CLEANUP=PASS')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--host':
        host(sys.argv[2])
    else:
        run(external=sys.argv[1:] == ['--external-owner'], refuse=sys.argv[1:] == ['--refuse'])
