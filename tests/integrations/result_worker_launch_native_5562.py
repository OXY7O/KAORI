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
        if mount.kind == 'bind' or mount.target in ('/etc/passwd', '/etc/group')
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


def details_image_id(image: str) -> str:
    return json.loads(docker('image', 'inspect', image))[0]['Id']


def host(tool_image: str, gate_image: str, checkout: str | None = None) -> None:

    # Production invokes Docker directly from its qualified controller. A
    # daemon checkout path can differ from that process's read-only mount.
    root = Path(checkout) if checkout else Path(__file__).resolve().parents[2]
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
    identity_prepared = False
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
        from scripts.devcontainer.worker_result_identity import prepare_identity_volume

        prepare_identity_volume(project, nonce, details_image_id(image), Path(__file__).resolve().parents[2])
        identity_prepared = True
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
        # A separate synthetic probe uses the same created launch flags and
        # isolated network, with no broker material or host connection. A
        # successful invalid-intake refusal alone cannot prove /dev/shm works.
        probe_code = """import base64, hashlib, os
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from app.common.secret_provider_contracts import SSHCredentialMaterial
from app.infrastructure_automation.ephemeral_ssh import SSHMaterialTarget, _worker_tmpfs_root, prepare_ephemeral_ssh
from scripts.devcontainer.worker_result_runtime import require_result_worker_identity
import subprocess
require_result_worker_identity()
assert os.getpid()==1 and os.geteuid()==1000
root=_worker_tmpfs_root()
assert os.statvfs(root).f_blocks * os.statvfs(root).f_frsize == 64 * 1024 * 1024
credential=SSHCredentialMaterial("fixture",Ed25519PrivateKey.generate())
hosts=[]
for i in range(1,4):
 pub=Ed25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.OpenSSH,serialization.PublicFormat.OpenSSH).decode("ascii")
 digest="sha256:"+hashlib.sha256(base64.b64decode(pub.split()[1])).hexdigest()
 hosts.append(SSHMaterialTarget("kaori-"+str(i),"192.168.200."+str(i),22,pub,digest,credential))
before=set(root.iterdir())
with prepare_ephemeral_ssh(tuple(hosts)) as files:
 assert files.config.parent.parent==root
 assert files.config.stat().st_mode & 0o777 == 0o600
 assert len(list(files.config.parent.glob("*.key")))==3
 assert subprocess.run(["ssh","-G","-F",str(files.config),"kaori-1"],capture_output=True).returncode==0
assert set(root.iterdir())==before
print("PRIVATE_SSH_TMPFS=PASS")
"""
        probe_args = [*args[:-8], '-B', '-c', probe_code]
        probe = docker(*probe_args).decode()
        try:
            probe_row = json.loads(docker('inspect', probe))[0]
            assert probe_row['HostConfig']['IpcMode'] == 'private'
            assert probe_row['HostConfig']['ShmSize'] == 64 * 1024 * 1024
            assert probe_row['HostConfig']['NetworkMode'] == packet['binding']['namespace']
            assert docker('start', '-ai', probe, data=b'') == b'PRIVATE_SSH_TMPFS=PASS'
            print('NATIVE_PRIVATE_SSH_TMPFS=PASS; three synthetic keys staged and cleared; no host access')
        finally:
            assert docker('rm', '-f', probe).decode() == probe
            assert docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + probe) == b''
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
        if identity_prepared:
            from scripts.devcontainer.worker_result_identity import remove_identity_volume

            remove_identity_volume(project, nonce)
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
    parser.add_argument('--checkout')
    args = parser.parse_args()
    if args.role == 'child':
        child()
    else:
        assert args.tool_image and args.gate_image
        host(args.tool_image, args.gate_image, args.checkout)


if __name__ == '__main__':
    main()
