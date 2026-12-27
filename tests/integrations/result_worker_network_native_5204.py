"""Real disposable nftables qualification, no application database or host SSH.

Run from the Docker host with an already-qualified local nft-capable tool
image config ID and an already-present Python fixture image config ID.
The tool image in this test is not a live deployment selection.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from scripts.devcontainer.worker_result_network import GateBinding, ResultNetworkGate

_SERVER = """import socket,threading,time
for port in (2222,8200,9999):
 s=socket.socket();s.bind(("0.0.0.0",port));s.listen()
 threading.Thread(target=lambda x: [c.close() for c,a in iter(x.accept,None)],args=(s,),daemon=True).start()
time.sleep(120)
"""


def docker(*args: str) -> str:
    result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=25, check=True)
    return result.stdout.strip()


def inspect(identifier: str) -> dict:
    return json.loads(docker('inspect', identifier))[0]


@dataclass(frozen=True, slots=True)
class FixtureHost:
    address: str
    port: int


def main(image: str, tool_image: str):
    project = 'kaori-result-fixture-' + uuid4().hex[:10]
    name = project + '_default'
    network = docker(
        'network',
        'create',
        '--label',
        'com.docker.compose.project=' + project,
        '--label',
        'kaori.fixture=' + project,
        name,
    )
    containers = []
    try:
        for i in range(4):
            args = [
                'run',
                '-d',
                '--pull',
                'never',
                '--network',
                network,
                '--label',
                'kaori.fixture=' + project,
                '--cap-drop',
                'ALL',
                '--user',
                '1000:1000',
                '--entrypoint',
                'python',
            ]
            if i == 0:
                args += [
                    '--label',
                    'com.docker.compose.project=' + project,
                    '--label',
                    'com.docker.compose.service=secret-store',
                ]
            containers.append(docker(*args, image, '-B', '-c', _SERVER))
        addresses = [inspect(c)['NetworkSettings']['Networks'][name]['IPAddress'] for c in containers]
        binding = GateBinding(project, network, containers[0], addresses[0], tool_image, uuid4().hex * 2)
        hosts = tuple(FixtureHost(address=a, port=2222) for a in addresses[1:])
        with ResultNetworkGate(binding) as gate:
            namespace = gate.closed_namespace()

            def probe(expected):
                code = (
                    'import socket\nassert socket.gethostbyname("secret-store")=='
                    + repr(addresses[0])
                    + '\nfor ip,port,want in '
                    + repr(expected)
                    + ':\n try:\n  with socket.create_connection((ip,port),timeout=.6): ok=True\n'
                    ' except OSError: ok=False\n assert ok==want,(port,want,ok)\nprint("PASS")'
                )
                assert (
                    docker(
                        'run',
                        '--rm',
                        '--pull',
                        'never',
                        '--network',
                        namespace,
                        '--cap-drop',
                        'ALL',
                        '--security-opt',
                        'no-new-privileges:true',
                        '--user',
                        '1000:1000',
                        '--read-only',
                        '--entrypoint',
                        'python',
                        image,
                        '-B',
                        '-c',
                        code,
                    )
                    == 'PASS'
                )

            probe([(addresses[0], 8200, False)])
            deadline = datetime.now(UTC) + timedelta(seconds=20)
            gate.activate(hosts, deadline=deadline)
            assert gate.verify_active(hosts)
            probe(
                [(addresses[0], 8200, True)]
                + [(a, 2222, True) for a in addresses[1:]]
                + [(a, 9999, False) for a in addresses]
                + [(addresses[0], 2222, False), ('127.0.0.11', 53, False)]
            )
            try:
                gate.activate(hosts, deadline=deadline)
            except ValueError:
                pass
            else:
                raise AssertionError('Repeated activation accepted')
            time.sleep(max(0, (deadline - datetime.now(UTC)).total_seconds()) + 0.2)
            assert inspect(gate.identifier)['State']['Running'] is True
            assert not gate.verify_active(hosts)
            probe([(addresses[0], 8200, False)] + [(a, 2222, False) for a in addresses[1:]])
            print('NATIVE_KERNEL_DEADLINE=PASS; gate alive but all four endpoints denied after cutoff', flush=True)
        assert gate.identifier is None
        print(
            'SOURCE_GATE_FIXTURE=PASS; closed baseline, verified exact four, six denied, retry denied, stable local name'
        )
    finally:
        for cid in reversed(containers):
            assert inspect(cid)['Config']['Labels']['kaori.fixture'] == project
            docker('rm', '-f', cid)
        assert json.loads(docker('network', 'inspect', network))[0]['Labels']['kaori.fixture'] == project
        docker('network', 'rm', network)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--image', required=True)
    parser.add_argument('--tool-image', required=True)
    options = parser.parse_args()
    main(options.image, options.tool_image)
