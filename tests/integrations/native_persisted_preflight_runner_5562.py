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
import tempfile
from pathlib import Path
from uuid import uuid4

MODULE = 'tests.integrations.worker_authority_custody_native_6460'


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True, stderr=subprocess.PIPE, timeout=40).strip()


def run(args):
    if not args.production_supervisor:
        return _run(args)
    import shutil

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if not args.accepted_git or not args.controller_image:
        raise ValueError('Exact accepted baseline Git and controller image required')
    accepted = Path(args.accepted_git).resolve(strict=True)
    env = {**os.environ, 'GIT_OPTIONAL_LOCKS': '0'}
    head = subprocess.check_output(
        ['git', '-C', str(accepted), 'rev-parse', 'HEAD'], env=env, text=True, timeout=15
    ).strip()
    if (
        head != '3047c4ab6c47bb83b8116de7eec3c2b83d9d5951'
        or subprocess.check_output(
            ['git', '-C', str(accepted), 'status', '--porcelain', '--untracked-files=all'],
            env=env,
            text=True,
            timeout=15,
        ).strip()
    ):
        raise ValueError('Fixture baseline changed; preserve target')
    if (
        not re.fullmatch(r'sha256:[0-9a-f]{64}', args.controller_image)
        or docker('image', 'inspect', '--format', '{{.Id}}', args.controller_image) != args.controller_image
    ):
        raise ValueError('Exact cached fixture controller required')
    with tempfile.TemporaryDirectory(prefix='kaori-qa-supervisor-') as folder:
        root = Path(folder)
        for role in ('reviewer', 'observer', 'provenance'):
            path = root / (role + '.pem')
            path.write_bytes(
                Ed25519PrivateKey.generate().private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                )
            )
            path.chmod(0o600)
        debug = root / 'debug'
        debug.mkdir()
        shutil.copyfile(Path(args.checkout) / '.vscode/automation-review.py', debug / 'automation-review.py')
        scope = {
            'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
        }
        (debug / 'automation-inventory-review.local.env').write_text(
            ''.join(k + '=' + v + '\n' for k, v in scope.items())
        )
        return _run(args, fixture=(root, scope, head, accepted))


def _run(args, fixture=None):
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
    if (
        docker(
            'volume',
            'create',
            '--label',
            'org.kaori.qa.temporary=' + project,
            '--label',
            'org.kaori.automation-worker-authority.project=' + project,
            '--label',
            'org.kaori.automation-worker-authority.purpose=independent-review',
            volume,
        )
        != volume
    ):
        raise ValueError('Fixture volume creation failed')
    parent = None
    try:
        fixture_mounts = []
        if fixture is not None:
            root, scope, head, accepted = fixture
            fixture_mounts = [
                '--label',
                'com.docker.compose.project=' + project,
                '--label',
                'com.docker.compose.service=workspace',
                '--mount',
                f'type=bind,source={root / "debug"},target=/workspace/kaori/.vscode,readonly',
                '--mount',
                f'type=bind,source={root},target=/fixture-supervisor-keys,readonly',
            ]
        parent = docker(
            'run',
            '-d',
            '--pull',
            'never',
            '--network',
            'none',
            '--read-only',
            '--label',
            'org.kaori.qa.temporary=' + (project if fixture is not None else parent_label),
            *fixture_mounts,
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
        if fixture is not None:
            # Inert fixture process only. The real canonical _DEBUG_SCOPE
            # reads these exact nonsecret selectors from /proc on each nonce;
            # no Flask server or live application session is started.
            debug_env = {
                'APP_ENV': 'development',
                'KAORI_DEV_VSCODE_NATIVE': '1',
                'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW': '1',
                'KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW': '1',
                **scope,
            }
            flags = []
            for key, value in debug_env.items():
                flags += ['-e', key + '=' + value]
            docker(
                'exec',
                '-d',
                '-u',
                'vscode',
                *flags,
                parent,
                'python',
                '-c',
                'import time;time.sleep(420)',
                '/workspace/kaori/.vscode/automation-review.py',
                '--port=5443',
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
        for key in (
            'KAORI_QA_FULL_SUPERVISOR_MEASUREMENT',
            'KAORI_QA_FULL_ROLE_TRANSPORT',
            'KAORI_QA_REAL_PUBLIC_PROOFS',
            'KAORI_QA_OBSERVED_HEADROOM_STRESS',
        ):
            env.pop(key, None)
        if fixture is not None:
            if args.full_supervisor_measurement:
                env['KAORI_QA_FULL_SUPERVISOR_MEASUREMENT'] = '1'
            if args.role_transport:
                env['KAORI_QA_FULL_ROLE_TRANSPORT'] = '1'
            if args.real_public_proofs:
                env['KAORI_QA_REAL_PUBLIC_PROOFS'] = '1'
            if args.observed_headroom_stress:
                env['KAORI_QA_OBSERVED_HEADROOM_STRESS'] = '1'
            env.update(
                KAORI_QA_NATIVE_SUPERVISOR='1',
                KAORI_QA_FIXTURE_WORKER_REF=args.worker_ref,
                KAORI_QA_SUPERVISOR_IMAGE=args.controller_image,
                KAORI_QA_FIXTURE_KEY_DIR=str(root),
                KAORI_QA_FIXTURE_HEAD=head,
                KAORI_QA_ACCEPTED_GIT=str(accepted),
            )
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
            if docker('inspect', '--format', '{{index .Config.Labels "org.kaori.qa.temporary"}}', parent) != (
                project if fixture is not None else parent_label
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
    parser.add_argument('--production-supervisor', action='store_true')
    parser.add_argument(
        '--full-supervisor-measurement',
        action='store_true',
        help='Use actual persisted fresh ledger, observer, measurement producers and guarded writer; no artificial freshness clamp',
    )
    parser.add_argument('--role-transport', action='store_true')
    parser.add_argument(
        '--real-public-proofs',
        action='store_true',
        help='Use actual persisted typed credential and console public proof verifiers with synthetic signed artifacts',
    )
    parser.add_argument(
        '--observed-headroom-stress',
        action='store_true',
        help='66 policy records per host, 12 expired typed generations, and actual elapsed wait to prior 27.721s original freshness headroom',
    )
    parser.add_argument('--accepted-git')
    parser.add_argument('--controller-image')
    args = parser.parse_args()
    if args.full_supervisor_measurement and not (args.production_supervisor and args.renewal_stress):
        parser.error('full supervisor measurement requires production supervisor and renewal stress')
    if args.role_transport and not args.full_supervisor_measurement:
        parser.error('role transport requires the full supervisor measurement fixture')
    if args.real_public_proofs and not args.role_transport:
        parser.error('real public proofs require separated role transport')
    if args.observed_headroom_stress and not args.real_public_proofs:
        parser.error('observed headroom stress requires actual public proof fixture')
    raise SystemExit(run(args))


if __name__ == '__main__':
    main()
