"""Actual closed selected-EE Docker launch/readback/retirement fixture.

All provider, network, and volume resources are disposable synthetic objects.
No live application DB, broker credentials, host SSH or authority is mounted.
The real fixed PID-1 entrypoint must refuse invalid protected intake.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from scripts.devcontainer.worker_result_network import GateBinding, ResultNetworkGate


def docker(*args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(['docker', *args], input=data, capture_output=True, check=True, timeout=30).stdout.strip()


def child() -> None:
    from dataclasses import replace

    from scripts.devcontainer.worker_result_launch import WorkerMount, create_args, launch_contract, qualify_container

    packet = json.loads(sys.stdin.buffer.read(2**20))
    spec = launch_contract(**{**packet['binding'], 'image_env': tuple(packet['binding']['image_env'])})
    mounts = tuple(
        mount
        if mount.kind == 'bind'
        else WorkerMount(
            'volume',
            packet['volume'],
            mount.target,
            'fixture/' + str(i) if mount.subpath else None,
        )
        for i, mount in enumerate(spec.mounts)
    )
    spec = replace(spec, mounts=mounts)
    if packet['kind'] == 'args':
        print(json.dumps(create_args(spec)))
    elif packet['kind'] == 'inspect':
        assert qualify_container(spec, packet['row'], packet['identifier'], phase='created')
        print('EXACT_NATIVE_CREATED=PASS')
    else:
        raise ValueError('Fixture operation refused')


def host(tool_image: str, gate_image: str) -> None:

    root = Path(__file__).resolve().parents[2]
    fixture = uuid4().hex
    project = 'kaori-dev-fresh-vscode-' + fixture[:16]
    volume = 'kaori-result-launch-fixture-' + fixture
    name = project + '_default'
    image = (
        'ghcr.io/oxy7o/kaori-automation-worker@sha256:b79850ba3ca9516a14812f90178a13800321b96655a40e52a9a9834b255fea67'
    )
    net = docker(
        'network',
        'create',
        '--label',
        'com.docker.compose.project=' + project,
        '--label',
        'kaori.fixture=' + fixture,
        name,
    ).decode()
    provider = None
    cid = None
    gate = None
    created_volume = False
    try:
        assert docker('volume', 'create', '--label', 'kaori.fixture=' + fixture, volume).decode() == volume
        created_volume = True
        setup = """from pathlib import Path
import os
p=Path('/fixture/fixture');p.mkdir()
for i in (2,3,5,6):
 f=p/str(i);f.write_text('{}');os.chown(f,1000,1000);f.chmod(0o600)
d=p/'4';d.mkdir();os.chown(d,1000,1000);d.chmod(0o700)
"""
        docker(
            'run',
            '--rm',
            '--pull',
            'never',
            '--network',
            'none',
            '--user',
            '0:0',
            '--mount',
            f'type=volume,source={volume},target=/fixture,volume-nocopy',
            '--entrypoint',
            'python',
            tool_image,
            '-B',
            '-c',
            setup,
        )
        provider = docker(
            'run',
            '-d',
            '--pull',
            'never',
            '--network',
            net,
            '--label',
            'com.docker.compose.project=' + project,
            '--label',
            'com.docker.compose.service=secret-store',
            '--label',
            'kaori.fixture=' + fixture,
            '--cap-drop',
            'ALL',
            '--user',
            '1000:1000',
            '--entrypoint',
            'python',
            tool_image,
            '-B',
            '-c',
            'import time;time.sleep(120)',
        ).decode()
        observed = json.loads(docker('inspect', provider))[0]
        provider_address = observed['NetworkSettings']['Networks'][name]['IPAddress']
        nonce = uuid4().hex + uuid4().hex
        binding = GateBinding(project, net, provider, provider_address, gate_image, nonce)
        gate = ResultNetworkGate(binding).__enter__()
        details = json.loads(docker('image', 'inspect', image))[0]
        packet = {
            'kind': 'args',
            'volume': volume,
            'binding': {
                'project': project,
                'connection_id': 2,
                'checkout': str(root),
                'task_id': str(uuid4()),
                'launch_nonce': nonce,
                'broker_pin': 'b' * 64,
                'namespace': gate.closed_namespace(),
                'image_id': details['Id'],
                'image_env': details['Config']['Env'],
            },
        }

        def qualified(data: dict) -> bytes:
            return docker(
                'run',
                '--rm',
                '-i',
                '--pull',
                'never',
                '--network',
                'none',
                '--user',
                '1000:1000',
                '--read-only',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--mount',
                f'type=bind,source={root},target=/workspace/kaori,readonly',
                '--workdir',
                '/workspace/kaori',
                '--entrypoint',
                'python',
                tool_image,
                '-B',
                '-m',
                'tests.integrations.result_worker_launch_native_5562',
                'child',
                data=json.dumps(data).encode(),
            )

        args = json.loads(qualified(packet))
        cid = docker(*args).decode()
        row = json.loads(docker('inspect', cid))[0]
        assert qualified({**packet, 'kind': 'inspect', 'row': row, 'identifier': cid}) == b'EXACT_NATIVE_CREATED=PASS'
        assert gate.closed_namespace() == packet['binding']['namespace']
        gate.capture_closed()  # actual kernel capture for independent replay
        result = subprocess.run(
            ['docker', 'start', '-ai', cid], input=b'', capture_output=True, timeout=15, check=False
        )
        assert result.returncode != 0 and result.stdout == b''
        assert b'Protected result worker entry refused; preserve target.' in result.stderr
        assert docker('rm', '-f', cid).decode() == cid
        assert docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + cid) == b''
        cid = None
        assert gate.closed_namespace() == packet['binding']['namespace']
        print(
            'NATIVE_RESULT_LAUNCH=PASS; selected EE, exact readonly mounts, closed gate, fixed entry refused invalid intake, exact local removal'
        )
    finally:
        if cid is not None:
            docker('rm', '-f', cid)
        if gate is not None:
            gate.close()
        if provider is not None:
            docker('rm', '-f', provider)
        if created_volume:
            docker('volume', 'rm', volume)
        docker('network', 'rm', net)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('role', choices=('host', 'child'))
    parser.add_argument('--tool-image')
    parser.add_argument('--gate-image')
    args = parser.parse_args()
    if args.role == 'child':
        child()
    else:
        assert args.tool_image and args.gate_image
        host(args.tool_image, args.gate_image)


if __name__ == '__main__':
    main()
