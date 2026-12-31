"""Actual Docker mount and unprivileged controller readback; synthetic activation only."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from tests.integrations.combined_prepared_roles_native_4800 import docker, require

TOOL = os.environ.get('KAORI_QA_SOURCE_IMAGE', 'kaori-qa-operator-console-ui:local')
MODULE = 'tests.integrations.combined_native_source_active_mount_fixture_4800'


def child(mode, volume):
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer.combined_native_source_owner_job import ManagedSourceActivation
    from tests.integrations.combined_native_installation_delivery_fixture_4800 import _SCOPE

    require(re.fullmatch(r'kaori-active-source-fixture-[a-f0-9]{12}', volume) is not None)
    active.VOLUME = volume
    scope = _SCOPE
    if mode == 'create':
        (Path('/fixture') / active._subpath(scope)).mkdir(parents=True, mode=0o755)
        print(json.dumps({r: active.active_source_selection_mount(scope, r) for r in ('writer', 'reader')}))
    elif mode in ('select', 'renew'):
        initial = mode == 'select'
        prior, successor = (None, '1' * 64) if initial else ('1' * 64, '5' * 64)
        marker = ManagedSourceActivation(scope, prior, successor, '2' * 64, '3' * 64, '4' * 64)
        if initial:
            active.read_managed_source_enrollment_activation = lambda **kw: marker
        else:
            active.read_managed_source_activation = lambda **kw: marker
        actual = active.select_managed_source_generation(
            scope=scope, read_scope=lambda: scope, activation_ports={}, initial=initial
        )
        require(actual.catalog_fingerprint == successor)
        print('ACTIVE_SOURCE_NATIVE_SELECTION=PASS; simulated activation; protected writer')
    elif mode in ('read', 'read-renewed'):
        require(os.geteuid() == 1000)
        actual = active.read_active_source_selection(scope=scope, read_scope=lambda: scope)
        require(actual.catalog_fingerprint == ('1' * 64 if mode == 'read' else '5' * 64))
        require(actual.execution_authorized is False and actual.full_preflight_verified is False)
        print('ACTIVE_SOURCE_NATIVE_READ_ONLY=PASS; unprivileged controller; simulated activation')
    elif mode == 'refuse':
        from app.infrastructure_automation.source import AutomationPilotDenied

        try:
            active.read_active_source_selection(scope=scope, read_scope=lambda: scope)
        except AutomationPilotDenied:
            print('ACTIVE_SOURCE_WRONG_MOUNT_REFUSAL=PASS')
        else:
            raise RuntimeError('Invalid active reader mount accepted')
    else:
        raise RuntimeError('Unknown fixture phase')


def host():
    volume = 'kaori-active-source-fixture-' + uuid4().hex[:12]
    image = docker('image', 'inspect', '--format', '{{.Id}}', TOOL)
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None)
    repo = Path(__file__).resolve().parents[2]
    docker('volume', 'create', volume)
    try:

        def run(mode, mount, *, user='0:0'):
            result = subprocess.run(
                [
                    'docker',
                    'run',
                    '--rm',
                    '--pull',
                    'never',
                    '--network',
                    'none',
                    '--user',
                    user,
                    '--read-only',
                    '--cap-drop',
                    'ALL',
                    '--security-opt',
                    'no-new-privileges:true',
                    '--mount',
                    f'type=bind,source={repo},target=/workspace/kaori,readonly',
                    '--mount',
                    mount,
                    '--workdir',
                    '/workspace/kaori',
                    '--entrypoint',
                    'python',
                    image,
                    '-B',
                    '-m',
                    MODULE,
                    'child',
                    mode,
                    volume,
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=35,
            )
            if result.returncode:
                print(result.stderr[-1400:], file=sys.stderr)
                raise RuntimeError('Disposable active source mount fixture failed: ' + mode)
            return result.stdout.strip()

        mounts = json.loads(run('create', f'type=volume,source={volume},target=/fixture,volume-nocopy'))
        print(run('select', mounts['writer']), flush=True)
        print(run('read', mounts['reader'], user='1000:1000'), flush=True)
        print(run('refuse', mounts['reader'].removesuffix(',readonly'), user='1000:1000'), flush=True)
        print(run('renew', mounts['writer']), flush=True)
        print(run('read-renewed', mounts['reader'], user='1000:1000'), flush=True)
    finally:
        docker('volume', 'rm', volume)


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == 'child':
        child(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 1:
        host()
    else:
        raise SystemExit(2)
