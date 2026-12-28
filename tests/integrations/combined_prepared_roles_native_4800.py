"""Actual disposable Docker CREATED-role inspection; no roles started.

Fixture-only volume remap, empty placeholder files, internal network, exact
synthetic project names. No installed authority, host access or signer used.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

MODULE = 'tests.integrations.combined_prepared_roles_native_4800'
ROLES = ('owner', 'reviewer', 'key-reviewer', 'measurement-custody')


def require(value):
    if not value:
        raise ValueError('Disposable prepared role inspection refused')


def checked(args, *, data=None, timeout=45):
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout, check=False)
    require(result.returncode == 0)
    return result.stdout


def docker(*args):
    return checked(['docker', *args]).decode().strip()


def parse_mount(raw):
    return dict(x.split('=', 1) for x in raw.split(',') if '=' in x)


def isolated_contract(packet, role):
    from app.infrastructure_automation.remote_combined_technical_lifecycle import CombinedLaunchReservation
    from scripts.devcontainer import portable_worker_custody_setup as custody
    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
    from scripts.devcontainer.worker_combined_technical_prepared_launch import prepared_role_args

    # Test-only remapping, never touch the installed portable-state volume.
    require(re.fullmatch(r'kaori-qa-prepared-[a-f0-9]{16}', packet['volume']) is not None)
    require(re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', packet['project']) is not None)
    require(packet['checkout'].startswith('/tmp/kaori-combined-app-'))
    custody.VOLUME = packet['volume']
    scope = {
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
    }
    b = BoundLedger(
        packet['project'],
        packet['cluster'],
        'a' * 40,
        'a' * 40,
        packet['image'],
        packet['checkout'],
        2,
        1,
        scope,
        b'',
        b'',
        b'',
        lambda: None,
    )
    reservation = CombinedLaunchReservation(packet['task_id'], packet['nonce'])
    return b, reservation, prepared_role_args(b, reservation, packet['request_fp'], role)


def derive():
    packet = json.loads(sys.stdin.buffer.read())
    print(json.dumps({role: isolated_contract(packet, role)[2] for role in ROLES}))


def verify():
    from scripts.devcontainer.worker_combined_technical_prepared_launch import qualify_prepared_role

    data = json.loads(sys.stdin.buffer.read())
    packet = data['packet']
    b, reservation, args = isolated_contract(packet, data['role'])
    require(
        qualify_prepared_role(
            b,
            reservation,
            packet['request_fp'],
            data['role'],
            data['id'],
            tuple(data['env']),
            data['row'],
            phase='created',
        )
    )
    print('ACTUAL_PREPARED_ROLE_INSPECTION=PASS; role=' + data['role'])


def seed():
    root = Path('/fixture').resolve(strict=True)
    values = json.loads(sys.stdin.buffer.read())
    for item in values:
        path = (root / item['subpath']).resolve()
        require(path.is_relative_to(root) and path != root)
        if item['file']:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture-only-empty-authority')
        else:
            path.mkdir(parents=True, exist_ok=True)


def host(image):
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None)
    root = Path(__file__).resolve().parents[2]
    require(str(root).startswith('/tmp/kaori-combined-app-'))
    key = uuid4().hex[:16]
    project = 'kaori-dev-fresh-vscode-' + key
    volume = 'kaori-qa-prepared-' + key
    label = 'org.kaori.qa.temporary=' + project
    packet = {
        'project': project,
        'volume': volume,
        'image': image,
        'checkout': str(root),
        'cluster': str(uuid4()),
        'task_id': str(uuid4()),
        'nonce': uuid4().hex * 2,
        'request_fp': uuid4().hex * 2,
    }
    common = [
        'docker',
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--read-only',
        '--log-driver',
        'none',
        '--user',
        '1000:1000',
        '--mount',
        f'type=bind,source={root},target=/workspace/kaori,readonly',
        '--workdir',
        '/workspace/kaori',
        '--entrypoint',
        'python',
        '-i',
        image,
        '-B',
        '-m',
        MODULE,
    ]
    roles = json.loads(checked([*common, 'derive'], data=json.dumps(packet).encode()))
    require(set(roles) == set(ROLES))
    volumes = set()
    paths = {}
    for args in roles.values():
        for i, arg in enumerate(args):
            if arg != '--mount':
                continue
            mount = parse_mount(args[i + 1])
            if mount['type'] != 'volume':
                continue
            name = mount['source']
            require(name == volume or name.startswith(project + '-'))
            volumes.add(name)
            if name == volume:
                path = mount['volume-subpath']
                require(path.startswith(project + '/'))
                paths[path] = {
                    'subpath': path,
                    'file': mount['target'].endswith(('.json', '.pem', '.crt', '/public-pin')),
                }
    made = []
    ids = []
    network = None
    verified = []
    try:
        existing = set(docker('volume', 'ls', '--format', '{{.Name}}').splitlines())
        require(not (existing & volumes))
        for name in sorted(volumes):
            require(docker('volume', 'create', '--label', label, name) == name)
            made.append(name)
        require(volume in made)
        seed_args = [
            'docker',
            'run',
            '--rm',
            '--pull',
            'never',
            '--network',
            'none',
            '--read-only',
            '--user',
            '0:0',
            '--log-driver',
            'none',
            '--mount',
            f'type=bind,source={root},target=/workspace/kaori,readonly',
            '--mount',
            f'type=volume,source={volume},target=/fixture,volume-nocopy',
            '--workdir',
            '/workspace/kaori',
            '--entrypoint',
            'python',
            '-i',
            image,
            '-B',
            '-m',
            MODULE,
            'seed',
        ]
        checked(seed_args, data=json.dumps(list(paths.values())).encode())
        network = docker('network', 'create', '--internal', '--label', label, project + '_default')
        require(re.fullmatch(r'[a-f0-9]{64}', network) is not None)
        image_row = json.loads(docker('image', 'inspect', image))
        require(len(image_row) == 1 and image_row[0]['Id'] == image)
        env = image_row[0]['Config']['Env']
        for role in ROLES:
            args = roles[role]
            require(args[0] == 'create')
            ident = docker(args[0], '--label', label, *args[1:])
            require(re.fullmatch(r'[a-f0-9]{64}', ident) is not None)
            ids.append(ident)
            row = json.loads(docker('inspect', '--type', 'container', ident))
            require(len(row) == 1 and row[0]['Config']['Labels']['org.kaori.qa.temporary'] == project)
            checked(
                [*common, 'verify'],
                data=json.dumps({'packet': packet, 'role': role, 'id': ident, 'env': env, 'row': row[0]}).encode(),
            )
            verified.append(role)
            print('ACTUAL_PREPARED_ROLE_INSPECTION=PASS; role=' + role, flush=True)
        require(verified == list(ROLES))
    finally:
        # Remove only exact ephemeral IDs with this unique fixture label.
        for ident in ids:
            rows = json.loads(docker('inspect', '--type', 'container', ident))
            require(
                len(rows) == 1
                and rows[0]['Id'] == ident
                and rows[0]['Config']['Labels']['org.kaori.qa.temporary'] == project
                and rows[0]['State']['Status'] == 'created'
                and rows[0]['State']['Running'] is False
            )
            require(docker('rm', ident) == ident)
        if network is not None:
            rows = json.loads(docker('network', 'inspect', network))
            require(
                len(rows) == 1 and rows[0]['Id'] == network and rows[0]['Labels']['org.kaori.qa.temporary'] == project
            )
            docker('network', 'rm', network)
        for name in reversed(made):
            rows = json.loads(docker('volume', 'inspect', name))
            require(
                len(rows) == 1 and rows[0]['Name'] == name and rows[0]['Labels']['org.kaori.qa.temporary'] == project
            )
            require(docker('volume', 'rm', name) == name)
        print('DISPOSABLE_PREPARED_ROLE_INSPECTION_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    mode = sys.argv[1]
    try:
        if mode == 'derive':
            derive()
        elif mode == 'verify':
            verify()
        elif mode == 'seed':
            seed()
        elif mode == 'host' and len(sys.argv) == 3:
            host(sys.argv[2])
        else:
            raise ValueError()
    except Exception:
        print('ACTUAL_PREPARED_ROLE_INSPECTION=REFUSED', file=sys.stderr)
        raise SystemExit(1) from None
