"""Host-side disposable SSH container lifecycle, stdlib only.

The provider/app-only fixture dependencies stay inside the pinned app
container. Never discover or contact a real target.
"""

import base64
import json
import re
from hashlib import sha256

from tests.integrations.combined_prepared_roles_native_4800 import require

_SSH_FIXTURE_IMAGE = 'sha256:84b0f27fa2b285578490fc79cac7b6b899b10095a39a5757a5384fecee8df27e'


def start_disposable_ssh_hosts(project, network, public, members, fixture):
    """Three test-only hosts on the exact generated private/internal network."""
    import subprocess
    import time

    from tests.integrations.combined_prepared_group_native_4800 import LABEL
    from tests.integrations.combined_prepared_roles_native_4800 import docker

    require(
        re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is not None
        and re.fullmatch(r'[a-f0-9]{64}', network) is not None
    )
    require(len(members) == 3 and not fixture and re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/=]+', public) is not None)
    net = json.loads(docker('network', 'inspect', network))[0]
    require(
        net['Id'] == network
        and net['Name'] == project + '_default'
        and net['Internal'] is True
        and net['Labels'][LABEL] == project
    )
    require(docker('image', 'inspect', '--format', '{{.Id}}', _SSH_FIXTURE_IMAGE) == _SSH_FIXTURE_IMAGE)
    start = """set -eu
# Synthetic VM-like source record inside this generated fixture only.
rm -f /etc/mtab
printf "/dev/kaori-fixture-root / overlay rw 0 0\n" > /etc/mtab
mkdir -p /home/fixture/.ssh
printf '%s\n' "$1" > /home/fixture/.ssh/authorized_keys
chown -R fixture:fixture /home/fixture/.ssh
chmod 700 /home/fixture/.ssh
chmod 600 /home/fixture/.ssh/authorized_keys
ssh-keygen -q -t ed25519 -N '' -f /tmp/host-ed25519
exec /usr/sbin/sshd -D -e -p 2222 -h /tmp/host-ed25519 -o UsePAM=no -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o PermitRootLogin=no -o AllowUsers=fixture -o AllowTcpForwarding=no -o X11Forwarding=no
"""
    for member in members:
        cid = docker(
            'run',
            '-d',
            '--pull',
            'never',
            '--network',
            network,
            '--label',
            LABEL + '=' + project,
            '--label',
            'kaori.qa.ssh-host=' + str(member['assignment']),
            '--log-driver',
            'none',
            '--entrypoint',
            '/bin/sh',
            _SSH_FIXTURE_IMAGE,
            '-ec',
            start,
            'fixture',
            public,
        )
        require(re.fullmatch(r'[a-f0-9]{64}', cid) is not None)
        fixture.append(cid)
        deadline = time.monotonic() + 20
        while True:
            key = subprocess.run(
                ['docker', 'exec', cid, 'cat', '/tmp/host-ed25519.pub'], capture_output=True, timeout=10
            )
            if key.returncode == 0:
                break
            require(time.monotonic() < deadline)
            time.sleep(0.2)
        row = json.loads(docker('inspect', '--type', 'container', cid))[0]
        require(
            row['Id'] == cid
            and row['Image'] == _SSH_FIXTURE_IMAGE
            and row['Config']['Labels'][LABEL] == project
            and row['State']['Running']
            and not row['HostConfig'].get('PortBindings')
            and not row['Mounts']
        )
        networks = row['NetworkSettings']['Networks']
        require(set(networks) == {project + '_default'} and networks[project + '_default']['NetworkID'] == network)
        address = networks[project + '_default']['IPAddress']
        from ipaddress import IPv4Address, IPv4Network

        require(any(IPv4Address(address) in IPv4Network(v['Subnet']) for v in net['IPAM']['Config']))
        public_host = ' '.join(key.stdout.decode('ascii').split()[:2])
        require(re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/=]+', public_host) is not None)
        member.update(
            address=address,
            port=2222,
            public_key=public_host,
            host_key_digest='sha256:' + sha256(base64.b64decode(public_host.split()[1], validate=True)).hexdigest(),
        )
    require(len(fixture) == 3 and len({m['address'] for m in members}) == 3)


def cleanup_disposable_ssh_hosts(project, network, fixture):
    from tests.integrations.combined_prepared_group_native_4800 import LABEL
    from tests.integrations.combined_prepared_roles_native_4800 import docker

    for cid in reversed(fixture):
        row = json.loads(docker('inspect', '--type', 'container', cid))[0]
        require(row['Id'] == cid and row['Image'] == _SSH_FIXTURE_IMAGE and row['Config']['Labels'][LABEL] == project)
        require(
            row['Config']['Labels']['kaori.qa.ssh-host'] in ('1', '2', '3')
            and row['NetworkSettings']['Networks'][project + '_default']['NetworkID'] == network
        )
        require(docker('rm', '-f', cid) == cid and not docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + cid))
