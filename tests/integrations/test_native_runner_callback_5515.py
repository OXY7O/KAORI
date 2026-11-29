"""Native local-only Runner callback QA; no remote source, secrets or application job."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import unittest
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

_MARKER = 'KAORI_QA_PARENT_MARKER'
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
"""


def _child(root: Path, mode: str) -> None:
    import ansible_runner

    from app.infrastructure_automation.remote_preflight_facts import (
        RemoteFactsStream,
        RemoteFactsTarget,
        _verify_stats,
    )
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
                    or not isinstance(facts.get('ansible_env'), dict)
                    or _MARKER in facts['ansible_env']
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
        except (KeyError, TypeError, ValueError):
            invalid = True
        return False

    runner = ansible_runner.run(
        private_data_dir=str(root),
        project_dir=str(root / 'project'),
        playbook='local.yml',
        inventory=str(root / 'inventory.ini'),
        limit='kaori_remote_pilot',
        ident='local-callback-qa',
        quiet=True,
        suppress_env_files=True,
        settings={
            'suppress_output_file': True,
            'suppress_ansible_output': True,
            'job_timeout': 60,
            'idle_timeout': 30,
        },
        event_handler=event_handler,
        cancel_callback=stream.cancel_callback if mode == 'deny' else lambda: invalid,
    )
    if mode == 'deny':
        # Deliberately incomplete setup result must never become partial facts.
        # Runner may finish before observing cancellation; this is not cessation proof.
        assert incomplete_setup and stream.cancel_callback()
        try:
            stream.finish(status=runner.status, rc=runner.rc)
        except AutomationPilotDenied:
            pass
        else:
            raise AssertionError('Incomplete facts accepted')
    else:
        assert not invalid and recap and seen == set(_ALIASES)
        assert runner.status == 'successful' and type(runner.rc) is int and runner.rc == 0
        artifacts = root / 'artifacts' / 'local-callback-qa'
        assert artifacts.is_dir()
        assert not (artifacts / 'stdout').exists()
        assert not (artifacts / 'stderr').exists()
        assert (artifacts / 'job_events').is_dir()
        assert not list((artifacts / 'job_events').glob('*.json'))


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
        with TemporaryDirectory(prefix='kaori-native-qa-', dir='/dev/shm') as directory:
            root = Path(directory)
            for name in ('project', 'home', 'local', 'remote', 'tmp', 'env'):
                (root / name).mkdir(mode=0o700)
            (root / 'project/local.yml').write_text(_PLAYBOOK, encoding='utf-8')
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
                'runpy.run_path(sys.argv[2])["_child"](Path(sys.argv[3]), sys.argv[4])'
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
            self.assertEqual(result.returncode, 0, f'Native local callback probe failed ({mode})')

    def test_native_callback_recap_and_suppression(self) -> None:
        self._run_probe('observe')

    def test_native_incomplete_facts_fail_closed(self) -> None:
        self._run_probe('deny')
