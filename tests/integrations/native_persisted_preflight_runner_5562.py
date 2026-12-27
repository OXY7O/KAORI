"""Disposable host-side launcher for the #5562 persisted native qualification.

Requires exact locally cached image references and an isolated source archive.
Creates its own labelled parent, public-only authority volume and fixture
provider/SSH targets; it never reads an existing application authority volume.
This is a QA entrypoint, not an operational or deployment command.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

MODULE = 'tests.integrations.worker_authority_custody_native_6460'


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True, stderr=subprocess.PIPE, timeout=40).strip()


def run(args):
    checkout = Path(args.checkout).resolve(strict=True)
    if (
        not checkout.is_dir()
        or not checkout.as_posix().startswith('/tmp/kaori-qa-')
        or (checkout / 'tests/integrations/native_persisted_preflight_runner_5562.py').resolve()
        != Path(__file__).resolve()
    ):
        raise ValueError('Expected exact isolated source archive')
    source = Path(args.remote_source).resolve(strict=True)
    if not source.is_dir():
        raise ValueError('Expected isolated reviewed fixture source')
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', args.config) or not re.fullmatch(r'[0-9a-f]{40}', args.revision):
        raise ValueError('Exact fixture worker config and source required')
    for image in (
        args.tool_image,
        args.gate_image,
        args.ssh_image,
        args.worker_ref,
        args.facts_ee,
        'postgres:16',
        'openbao/openbao:2.7.3',
    ):
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', docker('image', 'inspect', '--format', '{{.Id}}', image)):
            raise ValueError('Cached immutable fixture image required')
    project = 'kaori-dev-fresh-vscode-' + uuid4().hex[:16]
    parent_label = 'kaori-qa-native-' + uuid4().hex[:12]
    volume = project + '-automation-worker-authority'
    if volume in docker('volume', 'ls', '--format', '{{.Name}}').splitlines():
        raise ValueError('Fixture volume already exists')
    if docker('volume', 'create', '--label', 'org.kaori.qa.temporary=' + project, volume) != volume:
        raise ValueError('Fixture volume creation failed')
    parent = None
    try:
        parent = docker(
            'run',
            '-d',
            '--pull',
            'never',
            '--network',
            'none',
            '--read-only',
            '--label',
            'org.kaori.qa.temporary=' + parent_label,
            '--tmpfs',
            '/tmp:rw,nosuid,nodev,size=256m',
            '--mount',
            f'type=volume,source={volume},target=/run/kaori/automation-worker-authority,readonly,volume-nocopy',
            '--mount',
            f'type=bind,source={checkout},target={checkout},readonly',
            '--mount',
            f'type=bind,source={source},target=/fixture-source,readonly',
            '--workdir',
            str(checkout),
            '--entrypoint',
            'sleep',
            args.tool_image,
            '600',
        )
        cmd = [
            sys.executable,
            '-B',
            '-m',
            MODULE,
            'host',
            '--runtime-authority',
            '--tool-image',
            args.tool_image,
            '--worker-ref',
            args.worker_ref,
            '--config',
            args.config,
            '--revision',
            args.revision,
            '--gate-image',
            args.gate_image,
            '--ssh-image',
            args.ssh_image,
            '--facts-ee',
            args.facts_ee,
            '--remote-source',
            str(source),
            '--parent-workspace',
            parent,
            '--parent-checkout',
            str(checkout),
        ]
        env = {
            **os.environ,
            'KAORI_QA_REAL_PARENT_PIPE': '1',
            'KAORI_QA_REAL_MATERIAL_PLAN': '1',
            'KAORI_QA_NATIVE_UPSTREAM': '1',
            'KAORI_QA_NATIVE_PROJECT': project,
        }
        env.pop('KAORI_QA_RENEWAL_STRESS', None)
        if args.renewal_stress:
            env['KAORI_QA_RENEWAL_STRESS'] = '1'
        env.pop('KAORI_QA_AGED_MEASUREMENT', None)
        env.pop('KAORI_QA_AGED_SECONDS', None)
        result = subprocess.run(cmd, cwd=checkout, env=env, timeout=420, check=False)
        print('NATIVE_FIXTURE_EXIT=' + str(result.returncode), flush=True)
        return result.returncode
    finally:
        if parent is not None:
            if (
                docker('inspect', '--format', '{{index .Config.Labels "org.kaori.qa.temporary"}}', parent)
                != parent_label
            ):
                raise ValueError('Fixture parent cleanup scope refused')
            docker('rm', '-f', parent)
        if docker('volume', 'inspect', '--format', '{{index .Labels "org.kaori.qa.temporary"}}', volume) != project:
            raise ValueError('Fixture volume cleanup scope refused')
        if docker('volume', 'rm', volume) != volume:
            raise ValueError('Fixture volume cleanup refused')
        print('NATIVE_DISPOSABLE_PARENT_AND_PUBLIC_VOLUME_CLEANUP=PASS', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        'checkout',
        'remote-source',
        'tool-image',
        'gate-image',
        'ssh-image',
        'facts-ee',
        'worker-ref',
        'config',
        'revision',
    ):
        parser.add_argument('--' + name, required=True)
    parser.add_argument(
        '--renewal-stress',
        action='store_true',
        help='34 historical policies per host; original freshness capped by observed 27.721s headroom',
    )
    raise SystemExit(run(parser.parse_args()))


if __name__ == '__main__':
    main()
