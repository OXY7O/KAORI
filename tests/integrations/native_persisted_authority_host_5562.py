"""Host-side relay for disposable native persisted authority fixture only."""

from __future__ import annotations

import json
import os
import re
import select
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

ROLES = (
    'measurement-sign',
    'measurement-write',
    'admission-sign',
    'transition-sign',
    'decision-write',
    'result-sign',
    'result-write',
)
DEST = '/run/kaori/automation-worker-authority'
MODULE = 'tests.integrations.native_persisted_authority_5562'


def require(value):
    if not value:
        raise ValueError('Disposable authority relay refused')


def docker(*args):
    result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=35, check=True)
    return result.stdout.strip()


def packet(message):
    return (json.dumps(message, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii')


def line(process, deadline):
    require(process.stdout is not None and time.monotonic() < deadline)
    require(bool(select.select([process.stdout], [], [], max(0, deadline - time.monotonic()))[0]))
    raw = process.stdout.readline(262145)
    require(0 < len(raw) <= 262144 and raw.endswith(b'\n'))
    return raw


def read_parent_proof(parent, cutoff, *, guard=None):
    """Fixture-only nested relay; preserve the original native role cutoff."""
    guards = 0
    while True:
        require(time.monotonic() < cutoff)
        raw = line(parent, cutoff)
        if raw.startswith(b'REAL_OWNER_FRESH_PROFILE'):
            print(raw.decode('ascii', errors='replace')[:240], flush=True)
            continue
        if raw == b'FIXTURE_SUPERVISOR_GUARD\n':
            require(guard is not None and parent.stdin is not None and guards < 4)
            guard(cutoff)
            require(time.monotonic() < cutoff)
            guards += 1
            parent.stdin.write(b'FIXTURE_SUPERVISOR_CURRENT\n')
            parent.stdin.flush()
            continue
        require(raw.startswith(b'FIXTURE_AUTHORITY_PROOF='))
        return json.loads(raw.split(b'=', 1)[1])


class NativeFixtureRoles:
    def __init__(self, *, common, tool, tls, identities, network, metadata, remote_source=None):
        self.project = metadata['project']
        self.metadata = metadata
        require(re.fullmatch(r'kaori-dev-fresh-vscode-[0-9a-f]{16}', self.project) is not None)
        self.volume = self.project + '-automation-worker-authority'
        volume = json.loads(docker('volume', 'inspect', self.volume))[0]
        require(volume['Name'] == self.volume and volume['Labels']['org.kaori.qa.temporary'] == self.project)
        self.common = common
        self.tool = tool
        self.tls = tls
        self.identities = identities
        self.network = network
        self.remote_source = Path(remote_source).resolve(strict=True) if remote_source is not None else None
        self.children = {}
        self.used = set()

    def seed_pins(self):
        code = """import json,os,sys
from pathlib import Path
root=Path('/run/kaori/automation-worker-authority')
assert os.geteuid()==0 and not list(root.iterdir())
obj=json.loads(sys.stdin.readline())
assert set(obj)=={'root.pub','runtime-root.pub','runtime-admission-root.pub','transition-root.pub'}
for name,key in obj.items():
 assert len(bytes.fromhex(key))==32
 fd=os.open(root/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o444)
 with os.fdopen(fd,'wb') as f:f.write(key.encode('ascii')+b'\\n');f.flush();os.fsync(f.fileno())
"""
        pins = self.metadata['pins']
        data = {
            'root.pub': pins['review'],
            'runtime-root.pub': pins['measurement'],
            'runtime-admission-root.pub': pins['admission'],
            'transition-root.pub': pins['transition'],
        }
        out = subprocess.run(
            [
                'docker',
                'run',
                '--rm',
                '-i',
                '--pull',
                'never',
                '--network',
                'none',
                '--read-only',
                '--user',
                '0:0',
                '--mount',
                f'type=volume,source={self.volume},target={DEST},volume-nocopy',
                '--entrypoint',
                'python',
                self.tool,
                '-B',
                '-c',
                code,
            ],
            input=packet(data),
            capture_output=True,
            timeout=35,
        )
        require(out.returncode == 0)

    def prepare(self):
        require(not self.children)
        for role in ROLES:
            if os.environ.get('KAORI_QA_NATIVE_SUPERVISOR') == '1' and role in (
                'admission-sign',
                'transition-sign',
                'decision-write',
            ):
                continue
            if os.environ.get('KAORI_QA_FULL_SUPERVISOR_MEASUREMENT') == '1' and role in (
                'measurement-sign',
                'measurement-write',
            ):
                continue
            if os.environ.get('KAORI_QA_FULL_ROLE_TRANSPORT') == '1' and role in ('result-sign', 'result-write'):
                continue
            name = self.project + '-native-' + role
            require(name not in docker('ps', '-a', '--format', '{{.Names}}').splitlines())
            cmd = list(self.common)
            cmd += [
                '-i',
                '--name',
                name,
                '--label',
                'org.kaori.qa.temporary=' + self.project,
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
            ]
            if role.endswith('-write'):
                cmd[cmd.index('--user') + 1] = '0:0'
                # Match actual root-only production writer, not a broader role.
                # Disposable archive root is 0700 uid1000, as can be private local source.
                cmd += ['--cap-add', 'DAC_OVERRIDE']
                cmd += ['--network', 'none', '--mount', f'type=volume,source={self.volume},target={DEST},volume-nocopy']
            else:
                purpose = 'measurement' if role in ('measurement-sign', 'result-sign') else role.removesuffix('-sign')
                require(purpose in ('measurement', 'admission', 'transition'))
                cmd += [
                    '--mount',
                    f'type=volume,source={self.volume},target={DEST},volume-nocopy,readonly',
                    '--network',
                    self.network,
                    '--mount',
                    f'type=bind,src={self.tls / "server.crt"},dst=/fixture-ca.crt,readonly',
                    '--mount',
                    f'type=bind,src={self.identities / (purpose + ".pem")},dst=/run/kaori/worker-authority-custody/{purpose}.pem,readonly',
                    '-e',
                    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                    '-e',
                    'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
                ]
            if self.remote_source is not None and role in ('admission-sign', 'transition-sign'):
                # Existing reviewed disposable source, no provider or live data.
                require(self.remote_source.is_dir())
                cmd += ['--mount', f'type=bind,src={self.remote_source},dst=/fixture-source,readonly']
            cmd += [self.tool, '-B', '-m', MODULE, role]
            self.children[role] = (
                name,
                subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0),
            )
        cutoff = time.monotonic() + 35
        for role, (_, child) in self.children.items():
            try:
                require(json.loads(line(child, cutoff)) == {'kind': 'ready', 'role': role})
            except Exception:
                status = child.poll()
                stderr = child.stderr.read(10000) if status is not None and child.stderr is not None else b''
                category = next(
                    (
                        label
                        for label, token in [
                            ('permission', b'PermissionError'),
                            ('module', b'ModuleNotFoundError'),
                            ('otherwise', b'DISPOSABLE_NATIVE_PERSISTED_ROLE_REFUSED'),
                        ]
                        if token in stderr
                    ),
                    'unclassified',
                )
                print(f'PERSISTED_NATIVE_ROLE_PREWARM_REFUSED={role}; exit={status}; category={category}', flush=True)
                raise
        print('PERSISTED_NATIVE_AUTHORITY_ROLES_PREWARMED=' + str(len(self.children)), flush=True)

    def call(self, role, request, parent, *, guard=None):
        require(role in self.children and role not in self.used)
        self.used.add(role)
        _, child = self.children[role]
        require(child.stdin is not None and parent.stdin is not None)
        seconds = (datetime.fromisoformat(request['deadline']) - datetime.now(UTC)).total_seconds()
        require(0 < seconds <= (90 if role.startswith('result-') else 60))
        cutoff = time.monotonic() + seconds
        print(f'PERSISTED_NATIVE_ROLE_BEGIN={role}; remaining={seconds:.3f}s', flush=True)
        child.stdin.write(packet(request))
        child.stdin.flush()
        while True:
            message = json.loads(line(child, cutoff))
            kind = message.get('kind')
            if kind in ('verify-current', 'verify-result-current'):
                parent.stdin.write(packet(message))
                parent.stdin.flush()
                response = read_parent_proof(parent, cutoff, guard=guard)
                child.stdin.write(packet(response))
                child.stdin.flush()
                continue
            require(kind in ('signed', 'written'))
            require(child.wait(timeout=max(0.01, cutoff - time.monotonic())) == 0)
            parent.stdin.write(packet(message))
            parent.stdin.flush()
            print(
                f'PERSISTED_NATIVE_AUTHORITY_ROLE={role}; PASS; remaining={cutoff - time.monotonic():.3f}s', flush=True
            )
            return

    def call_pair(self, requests, parent):
        from concurrent.futures import ThreadPoolExecutor

        require(set(requests) == {'admission-sign', 'transition-sign'})
        require(not (set(requests) & self.used))
        self.used.update(requests)
        deadline = None
        for role, request in requests.items():
            require(role in self.children and 'projection' in request and len(request['candidates']) == 1)
            selected = datetime.fromisoformat(request['deadline'])
            require(deadline is None or selected == deadline)
            deadline = selected
        require(deadline is not None)
        seconds = (deadline - datetime.now(UTC)).total_seconds()
        require(0 < seconds <= 60)
        cutoff = time.monotonic() + seconds

        def sign(item):
            role, request = item
            _, child = self.children[role]
            require(child.stdin is not None)
            child.stdin.write(packet(request))
            child.stdin.flush()
            message = json.loads(line(child, cutoff))
            # This typed signer contract performs independent exact projection
            # and reviewer-proof checks in the native purpose role. No generic
            # relay or interactive verification channel is allowed for the pair.
            require(set(message) == {'kind', 'signature'} and message['kind'] == 'signed')
            require(child.wait(timeout=max(0.01, cutoff - time.monotonic())) == 0)
            return role, message

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = dict(pool.map(sign, requests.items()))
        require(time.monotonic() < cutoff and parent.stdin is not None)
        parent.stdin.write(packet(replies))
        parent.stdin.flush()
        print(f'PERSISTED_NATIVE_DECISION_PAIR=PASS; remaining={cutoff - time.monotonic():.3f}s', flush=True)

    def close(self):
        for name, child in self.children.values():
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            result = subprocess.run(
                ['docker', 'inspect', '--type', 'container', name], capture_output=True, text=True, timeout=15
            )
            if result.returncode == 0:
                row = json.loads(result.stdout)[0]
                require(row['Config']['Labels']['org.kaori.qa.temporary'] == self.project)
                require(docker('rm', '-f', row['Id']) == row['Id'])
        print('PERSISTED_NATIVE_AUTHORITY_ROLES_CLEANED', flush=True)
