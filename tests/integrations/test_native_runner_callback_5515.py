"""Native local-only Runner callback QA; no remote source, secrets or application job."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
import unittest
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

_MARKER = 'KAORI_QA_PARENT_MARKER'
_FAILURES = {
    11: 'setup callback shape or recap',
    12: 'Runner completion status',
    13: 'artifact directory missing',
    14: 'stdout artifact retained',
    15: 'stderr artifact retained',
    16: 'event directory missing',
    17: 'event JSON retained',
    18: 'unexpected probe exception',
    19: 'incomplete-facts rejection',
    20: 'native driver denied',
    21: 'local workload start not observed',
    22: 'local lifecycle terminal status mismatch',
    23: 'local workload still alive',
}
_ALIASES = ('kaori-1', 'kaori-2', 'kaori-3')
_PLAYBOOK = """---
- name: Native callback qualification fixture
  hosts: kaori_remote_pilot
  connection: local
  gather_facts: false
  become: false
  vars:
    ansible_python_interpreter: "{{ ansible_playbook_python }}"
  tasks:
    - name: Gather bounded local facts
      ansible.builtin.setup:
        filter:
          - ansible_env
          - ansible_kernel
      register: local_facts
      failed_when: >-
        local_facts.ansible_facts.ansible_env is not defined or
        'KAORI_QA_PARENT_MARKER' in local_facts.ansible_facts.ansible_env
"""

_LIFECYCLE_PLAYBOOK = """---
- name: Local native lifecycle fixture
  hosts: kaori_remote_pilot
  connection: local
  gather_facts: false
  become: false
  vars:
    ansible_python_interpreter: "{{ ansible_playbook_python }}"
  tasks:
    - name: Observe bounded local workload termination
      ansible.builtin.command:
        argv:
          - "{{ ansible_playbook_python }}"
          - "-c"
          - >-
            import os, time; from pathlib import Path;
            pid = os.getpid();
            start = Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19];
            Path(os.environ['TMPDIR'], 'native-workload-started').write_text(f'{pid} {start}');
            time.sleep(120)
"""


def _local_identity_alive(pid: int, start: str) -> bool:
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    except FileNotFoundError:
        return False
    return fields[19] == start and fields[0] != 'Z'


def _child(root: Path, mode: str) -> None:

    from app.infrastructure_automation.remote_preflight_facts import (
        RemoteFactsStream,
        RemoteFactsTarget,
        _verify_stats,
    )
    from app.infrastructure_automation.remote_runner_execution import _run_prepared_native, _run_supervised_native
    from app.infrastructure_automation.source import AutomationPilotDenied

    assert os.geteuid() != 0
    assert version('ansible-core') == '2.19.15'
    assert version('ansible-runner') == '2.4.3'
    assert _MARKER not in os.environ
    targets = tuple(
        RemoteFactsTarget(alias, f'00000000-0000-4000-8000-{index:012d}', role)
        for index, (alias, role) in enumerate(zip(_ALIASES, ('control_plane', 'worker', 'worker')), start=1)
    )
    stream = RemoteFactsStream(targets)
    seen: set[str] = set()
    recap = False
    invalid = False
    incomplete_setup = False

    def event_handler(event: dict[str, Any]) -> bool:
        nonlocal recap, invalid, incomplete_setup
        if mode == 'deny':
            if event.get('event') == 'runner_on_ok' and not stream.cancel_callback():
                data = event.get('event_data', {})
                facts = data.get('res', {}).get('ansible_facts', {})
                incomplete_setup = (
                    data.get('host') in _ALIASES
                    and data.get('task_action') in ('setup', 'ansible.builtin.setup')
                    and 'ansible_kernel' in facts
                    and 'ansible_distribution' not in facts
                )
            return stream.event_handler(event)
        try:
            kind = event.get('event')
            if kind == 'runner_on_ok':
                data = event['event_data']
                alias = data['host']
                result = data['res']
                facts = result['ansible_facts']
                if (
                    alias not in _ALIASES
                    or alias in seen
                    or data['task_action'] not in ('setup', 'ansible.builtin.setup')
                    or result['changed'] is not False
                    or not isinstance(facts.get('ansible_kernel'), str)
                    or result.get('failed_when_result') is not False
                    or (
                        'ansible_env' in facts
                        and (not isinstance(facts['ansible_env'], dict) or _MARKER in facts['ansible_env'])
                    )
                ):
                    invalid = True
                else:
                    seen.add(alias)
            elif kind == 'playbook_on_stats':
                if recap or seen != set(_ALIASES):
                    invalid = True
                _verify_stats(event['event_data'], set(_ALIASES))
                recap = True
            elif kind in ('runner_on_failed', 'runner_on_unreachable', 'runner_on_skipped'):
                invalid = True
        except (KeyError, TypeError, ValueError, AutomationPilotDenied):
            invalid = True
        return False

    lifecycle = mode in ('cancel', 'timeout')
    marker = root / 'tmp/native-workload-started'
    try:
        runner = _run_supervised_native(
            lambda: _run_prepared_native(
                root=root,
                project=root / 'project',
                inventory=root / 'inventory.ini',
                playbook='local.yml',
                limit=_ALIASES[0] if lifecycle else 'kaori_remote_pilot',
                on_event=(lambda event: False) if lifecycle else event_handler,
                cancel=(
                    (lambda: mode == 'cancel' and marker.is_file())
                    if lifecycle
                    else stream.cancel_callback
                    if mode == 'deny'
                    else lambda: invalid
                ),
            )
        )
    except AutomationPilotDenied:
        raise SystemExit(20) from None
    if lifecycle:
        if not marker.is_file():
            raise SystemExit(21)
        pid_text, start = marker.read_text().split()
        pid = int(pid_text)
        if pid <= 1 or pid == os.getpid() or not start.isdecimal():
            raise SystemExit(21)
        expected = 'canceled' if mode == 'cancel' else 'timeout'
        if runner.status != expected or runner.rc != 254:
            raise SystemExit(22)
        deadline = time.monotonic() + 5
        while _local_identity_alive(pid, start) and time.monotonic() < deadline:
            time.sleep(0.1)
        if _local_identity_alive(pid, start):
            raise SystemExit(23)
    elif mode == 'deny':
        # Deliberately incomplete setup result must never become partial facts.
        # Runner may finish before observing cancellation; this is not cessation proof.
        if not incomplete_setup or not stream.cancel_callback():
            raise SystemExit(19)
        try:
            stream.finish(status=runner.status, rc=runner.rc)
        except AutomationPilotDenied:
            pass
        else:
            raise SystemExit(19)
    else:
        if invalid or not recap or seen != set(_ALIASES):
            raise SystemExit(11)
        if runner.status != 'successful' or type(runner.rc) is not int or runner.rc != 0:
            raise SystemExit(12)
        artifacts = root / 'artifacts' / 'native-preflight'
        if not artifacts.is_dir():
            raise SystemExit(13)
        if (artifacts / 'stdout').exists():
            raise SystemExit(14)
        if (artifacts / 'stderr').exists():
            raise SystemExit(15)
        if not (artifacts / 'job_events').is_dir():
            raise SystemExit(16)
        if list((artifacts / 'job_events').glob('*.json')):
            raise SystemExit(17)


def _probe(root: Path, mode: str) -> None:
    try:
        _child(root, mode)
    except Exception:
        # Never print exception details, raw facts, paths or Runner output.
        raise SystemExit(18) from None


@unittest.skipUnless(
    os.geteuid() != 0
    and importlib.util.find_spec('ansible_runner') is not None
    and importlib.util.find_spec('ansible') is not None,
    'Native non-root automation-worker toolchain required',
)
class NativeRunnerCallbackTests(unittest.TestCase):
    def _run_probe(self, mode: str) -> None:
        # In CI this runs inside the existing non-root image with --network none.
        # Use only an explicit environment, not Runner envvars merged with parent.
        from app.infrastructure_automation.ephemeral_ssh import _worker_tmpfs_root
        from app.infrastructure_automation.remote_runner_settings import write_remote_runner_settings

        with TemporaryDirectory(prefix='kaori-native-qa-', dir=_worker_tmpfs_root()) as directory:
            root = Path(directory)
            for name in ('project', 'home', 'local', 'remote', 'tmp'):
                (root / name).mkdir(mode=0o700)
            write_remote_runner_settings(root)
            playbook = _LIFECYCLE_PLAYBOOK if mode in ('cancel', 'timeout') else _PLAYBOOK
            (root / 'project/local.yml').write_text(playbook, encoding='utf-8')
            inventory = '[kaori_remote_pilot]\n' + ''.join(
                f'{alias} ansible_connection=local ansible_host=127.0.0.1\n' for alias in _ALIASES
            )
            (root / 'inventory.ini').write_text(inventory, encoding='ascii')
            (root / 'ansible.cfg').write_text('[defaults]\nretry_files_enabled = False\n', encoding='ascii')
            env = {
                'PATH': f'{Path(sys.executable).parent}:/usr/bin:/bin',
                'HOME': str(root / 'home'),
                'LANG': 'C.UTF-8',
                'TMPDIR': str(root / 'tmp'),
                'ANSIBLE_CONFIG': str(root / 'ansible.cfg'),
                'ANSIBLE_LOCAL_TEMP': str(root / 'local'),
                'ANSIBLE_REMOTE_TEMP': str(root / 'remote'),
                'ANSIBLE_HOST_KEY_CHECKING': 'True',
            }
            bootstrap = (
                'import runpy, sys; from pathlib import Path; '
                'sys.path.insert(0, sys.argv[1]); '
                'runpy.run_path(sys.argv[2])["_probe"](Path(sys.argv[3]), sys.argv[4])'
            )
            with patch.dict(os.environ, {_MARKER: 'synthetic-parent-only'}):
                result = subprocess.run(
                    [
                        sys.executable,
                        '-I',
                        '-c',
                        bootstrap,
                        str(Path.cwd()),
                        str(Path(__file__).resolve()),
                        str(root),
                        mode,
                    ],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=90,
                    check=False,
                )
            category = _FAILURES.get(result.returncode, 'unclassified probe failure')
            self.assertEqual(result.returncode, 0, f'Native local callback probe failed ({mode}): {category}')

    def test_native_callback_recap_and_suppression(self) -> None:
        self._run_probe('observe')

    def test_native_incomplete_facts_fail_closed(self) -> None:
        self._run_probe('deny')

    def test_native_local_task_cancellation(self) -> None:
        self._run_probe('cancel')

    def test_native_local_task_timeout(self) -> None:
        self._run_probe('timeout')
