"""Host relay for the disposable actual production decision supervisor.

Only one labelled fixture controller, one fixture state/source volume pair;
all credential material is generated exclusively by the disposable test.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from tests.integrations.native_persisted_authority_host_5562 import docker, line, packet, require

MODULE = 'tests.integrations.native_runtime_supervisor_5562'


class NativeDecisionSupervisor:
    def __init__(self, roles, *, workspace, checkout):
        self.roles = roles
        self.project = roles.project
        self.workspace = workspace
        self.checkout = str(Path(checkout).resolve(strict=True))
        require(self.checkout.startswith('/tmp/kaori-qa-'))
        self.state = self.project + '-fixture-supervisor-state'
        self.source = self.project + '-remote-review-source'
        self.name = self.project + '-fixture-supervisor'
        self.made = []
        self.process = None
        self.ready = False
        self.worker = None
        self.observed = None
        self.role_launch = None
        self.owner_public_volume = self.project + '-fixture-owner-public'
        self.owner_tests_volume = self.project + '-fixture-owner-tests'
        self.launch = None
        self.fixture_root = roles.identities.parent
        self.controller_image = os.environ['KAORI_QA_SUPERVISOR_IMAGE']
        self.accepted_git = os.environ['KAORI_QA_ACCEPTED_GIT']
        self.key_dir = Path(os.environ['KAORI_QA_FIXTURE_KEY_DIR'])
        require(str(self.key_dir).startswith('/tmp/kaori-qa-supervisor-') and self.key_dir.is_dir())

    def prepare(self, appointment, owner_public=None):
        require(self.process is None and not self.made)
        project = self.project
        volumes = [self.state, self.source]
        if owner_public is not None:
            require(os.environ.get('KAORI_QA_FULL_ROLE_TRANSPORT') == '1')
            volumes += [
                self.owner_public_volume,
                self.owner_tests_volume,
                project + '-issuer-authority',
                project + '-ssh-trust-authority',
            ]
        for volume in volumes:
            require(volume not in docker('volume', 'ls', '--format', '{{.Name}}').splitlines())
            require(docker('volume', 'create', '--label', 'org.kaori.qa.temporary=' + project, volume) == volume)
            self.made.append(volume)
        mount_code = f'type=bind,source={self.checkout},target=/workspace/kaori,readonly'
        seed = [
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
            '--tmpfs',
            '/tmp:rw,nosuid,nodev,size=128m',
            '--log-driver',
            'none',
            '--mount',
            mount_code,
            '--mount',
            f'type=bind,source={self.fixture_root},target=/fixture-native,readonly',
            '--mount',
            f'type=bind,source={self.roles.remote_source},target=/fixture-reviewed-source,readonly',
            '--mount',
            f'type=volume,source={self.state},target=/fixture-state,volume-nocopy',
            '--mount',
            f'type=volume,source={self.source},target=/review-source,volume-nocopy',
        ]
        for role in ('reviewer', 'observer'):
            seed += [
                '--mount',
                f'type=bind,source={self.key_dir / (role + ".pem")},target=/fixture-{role}.pem,readonly',
            ]
        seed += [
            '-i',
            '--workdir',
            '/workspace/kaori',
            '--entrypoint',
            'python',
            self.roles.tool,
            '-B',
            '-m',
            MODULE,
            'seed',
            '--project',
            project,
            '--image',
            self.roles.tool,
        ]
        result = subprocess.run(seed, input=packet({'appointment': appointment}), capture_output=True, timeout=45)
        require(result.returncode == 0 and result.stdout.strip() == b'FIXTURE_SUPERVISOR_STATE_SEEDED')
        if owner_public is not None:
            writer = 'import sys,os,json;from pathlib import Path;p=Path("/fixture-public/public.json");raw=sys.stdin.buffer.read(65537);assert 0<len(raw)<=65536 and json.dumps(json.loads(raw),sort_keys=True,separators=(",",":")).encode("ascii")+bytes([10])==raw; p.write_bytes(raw[:-1]);os.chown(p,1000,1000);p.chmod(0o400);os.chown(p.parent,1000,1000);p.parent.chmod(0o700);print("FIXTURE_OWNER_PUBLIC_SEEDED")'
            seeded = subprocess.run(
                [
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
                    '-i',
                    '--mount',
                    f'type=volume,source={self.owner_public_volume},target=/fixture-public,volume-nocopy',
                    '--entrypoint',
                    'python',
                    self.roles.tool,
                    '-B',
                    '-c',
                    writer,
                ],
                input=packet(owner_public),
                capture_output=True,
                timeout=30,
            )
            require(seeded.returncode == 0 and seeded.stdout.strip() == b'FIXTURE_OWNER_PUBLIC_SEEDED')
            # Exact shared public evidence for the unchanged native reviewer
            # and owner resolver. Root writer is disposable, no native key.
            issuer_seed = (
                'import json,os,re,sys;from pathlib import Path;'
                'root=Path("/fixture-issuer");data=json.loads(sys.stdin.buffer.read(65537));'
                'assert len(data) in (2,3,15) and "root.pub" in data and '
                'all(k=="root.pub" or re.fullmatch(r"(?:deployment|credential)-[a-f0-9]{64}(?:-[0-9]{4})?[.]json",k) for k in data);'
                'assert not list(root.iterdir());'
                '[(p.write_bytes(bytes.fromhex(data[p.name])),p.chmod(0o444)) for p in (root/k for k in data)];'
                'os.chown(root,0,0);root.chmod(0o755);print("FIXTURE_SIGNED_ISSUER_SEEDED")'
            )
            issuer_result = subprocess.run(
                [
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
                    '-i',
                    '--mount',
                    f'type=volume,source={project}-issuer-authority,target=/fixture-issuer,volume-nocopy',
                    '--entrypoint',
                    'python',
                    self.roles.tool,
                    '-B',
                    '-c',
                    issuer_seed,
                ],
                input=packet(owner_public['issuer_files']),
                capture_output=True,
                timeout=30,
            )
            require(issuer_result.returncode == 0 and issuer_result.stdout.strip() == b'FIXTURE_SIGNED_ISSUER_SEEDED')
            if owner_public['real_public_proofs']:
                console_seed = (
                    'import json,os,re,sys;from pathlib import Path;'
                    'root=Path("/fixture-console");data=json.loads(sys.stdin.buffer.read(65537));'
                    'assert len(data)==4 and "root.pub" in data and '
                    'all(k=="root.pub" or re.fullmatch(r"console-[a-f0-9]{64}\\.json",k) for k in data);'
                    'assert not list(root.iterdir());'
                    '[(p.write_bytes(bytes.fromhex(data[p.name])),p.chmod(0o444)) for p in (root/k for k in data)];'
                    'os.chown(root,0,0);root.chmod(0o755);print("FIXTURE_SIGNED_CONSOLE_SEEDED")'
                )
                console_result = subprocess.run(
                    [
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
                        '-i',
                        '--mount',
                        f'type=volume,source={project}-ssh-trust-authority,target=/fixture-console,volume-nocopy',
                        '--entrypoint',
                        'python',
                        self.roles.tool,
                        '-B',
                        '-c',
                        console_seed,
                    ],
                    input=packet(owner_public['console_files']),
                    capture_output=True,
                    timeout=30,
                )
                require(
                    console_result.returncode == 0 and console_result.stdout.strip() == b'FIXTURE_SIGNED_CONSOLE_SEEDED'
                )

            # Docker Desktop rewrites a new tests bind source to its
            # daemon alias. Use a separately labelled fixture-only volume
            # seeded from the exact read-only archive instead. The production
            # owner mount qualifier is unchanged, not relaxed.
            tests_seed = subprocess.run(
                [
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
                    mount_code,
                    '--mount',
                    f'type=volume,source={self.owner_tests_volume},target=/fixture-tests,volume-nocopy',
                    '--entrypoint',
                    'sh',
                    self.roles.tool,
                    '-c',
                    'cp -a /workspace/kaori/tests/. /fixture-tests/ && chown 1000:1000 /fixture-tests && chmod 0755 /fixture-tests && echo FIXTURE_OWNER_TESTS_SEEDED',
                ],
                capture_output=True,
                timeout=60,
            )
            require(tests_seed.returncode == 0 and tests_seed.stdout.strip() == b'FIXTURE_OWNER_TESTS_SEEDED')

        # Deliberately inert, isolated fixture worker: exact cached worker
        # image/labels and RO fixed mounts, no network, no Celery or SSH.
        ref = os.environ['KAORI_QA_FIXTURE_WORKER_REF']
        import re

        require(re.fullmatch(r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[0-9a-f]{64}', ref) is not None)
        self.worker = docker(
            'run',
            '-d',
            '--pull',
            'never',
            '--network',
            'none',
            '--read-only',
            '--user',
            '1000:1000',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--no-healthcheck',
            '--label',
            'org.kaori.qa.temporary=' + project,
            '--label',
            'com.docker.compose.project=' + project,
            '--label',
            'com.docker.compose.service=automation-worker',
            '--hostname',
            'fixture-observer-' + project[-8:],
            '-e',
            'AUTOMATION_EXECUTION_ENABLED=false',
            '-e',
            'KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW=0',
            '-e',
            'KAORI_LOCAL_REMOTE_REVIEW_SOURCE=/run/kaori/remote-preflight-source',
            '--mount',
            f'type=volume,source={project}-automation-worker-authority,target=/run/kaori/automation-worker-authority,readonly,volume-nocopy',
            '--mount',
            f'type=volume,source={self.source},target=/run/kaori/remote-preflight-source,readonly,volume-nocopy',
            '--entrypoint',
            'sleep',
            ref,
            '600',
        )
        require(re.fullmatch(r'[a-f0-9]{64}', self.worker) is not None)
        group = str(Path('/var/run/docker.sock').stat().st_gid)
        self.process = subprocess.Popen(
            [
                'docker',
                'run',
                '--rm',
                '--pull',
                'never',
                '--network',
                'none',
                '--read-only',
                '--user',
                '1000:1000',
                '--group-add',
                group,
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--log-driver',
                'none',
                '--name',
                self.name,
                '--label',
                'org.kaori.qa.temporary=' + project,
                '--tmpfs',
                '/tmp:rw,nosuid,nodev,size=128m',
                '-i',
                '--mount',
                mount_code,
                '--mount',
                f'type=bind,source={self.accepted_git},target=/fixture-git,readonly',
                '--mount',
                f'type=volume,source={self.state},target=/fixture-state,volume-nocopy,readonly',
                '--mount',
                'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock',
                '--mount',
                f'type=bind,source={self.key_dir / "provenance.pem"},target=/fixture-provenance.pem,readonly',
                '-e',
                'GIT_CONFIG_COUNT=1',
                '-e',
                'GIT_CONFIG_KEY_0=safe.directory',
                '-e',
                'GIT_CONFIG_VALUE_0=/fixture-git',
                '--workdir',
                '/workspace/kaori',
                '--entrypoint',
                'python',
                self.controller_image,
                '-B',
                '-m',
                MODULE,
                'run',
                '--project',
                project,
                '--image',
                self.roles.tool,
                '--checkout',
                self.checkout,
                '--state-volume',
                self.state,
                '--workspace',
                self.workspace,
                '--connection',
                str(json.loads(bytes.fromhex(appointment))['connection_id']),
                *(['--role-public-volume', self.owner_public_volume] if owner_public is not None else []),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        cutoff = time.monotonic() + 110
        while True:
            raw = line(self.process, cutoff)
            if raw.startswith(b'SUPERVISOR_READY='):
                ready = json.loads(raw.split(b'=', 1)[1])
                require(ready['roles'] == 8)
                self.launch = ready['launch_nonce']
                self.observed = {k: ready[k] for k in ('worker_identity', 'runtime_identity')}
                if owner_public is not None:
                    self.role_launch = ready['role_launch']
                    require(self.role_launch['launch_nonce'] == self.launch)
                require(self.observed['runtime_identity'] == self.worker)
                self.ready = True
                print(
                    f'ACTUAL_PRODUCTION_SUPERVISOR_PREWARM=PASS; 8 exact roles; elapsed_ms={ready["elapsed_ms"]}',
                    flush=True,
                )
                return
            require(
                raw.startswith(
                    (
                        b'REMOTE_PREFLIGHT_STAGE_',
                        b'FIXTURE_ROLE_PREWARM_STAGE=',
                        b'FIXTURE_OWNER_PIPE_PROFILE=',
                        b'FIXTURE_OWNER_PIPE_EXCEPTION=',
                        b'SUPERVISOR_FIXTURE_EXCEPTION=',
                        b'ACTUAL_FIXTURE_SEPARATE_ROLE_PAIR_AND_NATIVE_RESULT_KEYS_PREWARM=PASS',
                    )
                )
            )
            print(raw.decode('ascii').strip(), flush=True)

    def measure(self, request, parent):
        require(self.ready and self.process is not None and self.process.stdin is not None and parent.stdin is not None)
        require(set(request) == {'kind', 'wire', 'nonce'} and request['kind'] == 'measure')
        cutoff = time.monotonic() + 70
        print('ACTUAL_PRODUCTION_MEASUREMENT_SUPERVISOR_ENTER', flush=True)
        self.process.stdin.write(packet(request))
        self.process.stdin.flush()
        while True:
            raw = line(self.process, cutoff)
            if raw.startswith(b'SUPERVISOR_LEDGER_REQUEST='):
                payload = json.loads(raw.split(b'=', 1)[1])
                require(payload == {'kind': 'read-ledger'})
                parent.stdin.write(packet(payload))
                parent.stdin.flush()
                reply = line(parent, cutoff)
                require(reply.startswith(b'FIXTURE_SUPERVISOR_LEDGER='))
                self.process.stdin.write(packet(json.loads(reply.split(b'=', 1)[1])))
                self.process.stdin.flush()
            elif raw.startswith(b'SUPERVISOR_MEASUREMENT='):
                payload = json.loads(raw.split(b'=', 1)[1])
                require(set(payload) == {'statement', 'signature', 'deadline'})
                parent.stdin.write(packet(payload))
                parent.stdin.flush()
                remaining = (datetime.fromisoformat(payload['deadline']) - datetime.now(UTC)).total_seconds()
                print(f'ACTUAL_PRODUCTION_MEASUREMENT_WRITER=PASS; original remaining={remaining:.3f}s', flush=True)
                return
            elif raw.startswith(
                (b'REMOTE_PREFLIGHT_STAGE_', b'SUPERVISOR_FIXTURE_STAGE=', b'SUPERVISOR_FIXTURE_EXCEPTION=')
            ):
                print(raw.decode('ascii').strip(), flush=True)
            else:
                raise ValueError('Unexpected full measurement supervisor fixture output')

    def deliver(self, request, parent):
        require(self.ready and self.process is not None and self.process.stdin is not None and parent.stdin is not None)
        seconds = (datetime.fromisoformat(request['deadline']) - datetime.now(UTC)).total_seconds()
        require(0 < seconds <= 60)
        cutoff = time.monotonic() + seconds
        print('ACTUAL_PRODUCTION_SUPERVISOR_DELIVER_ENTER', flush=True)
        self.process.stdin.write(packet(request))
        self.process.stdin.flush()
        while True:
            raw = line(self.process, cutoff)
            if raw.startswith(b'SUPERVISOR_PROJECTION_REQUEST='):
                print('ACTUAL_PRODUCTION_SUPERVISOR_PROJECTION_REQUEST', flush=True)
                payload = json.loads(raw.split(b'=', 1)[1])
                require(set(payload) == {'scope'})
                parent.stdin.write(packet({'kind': 'read-projection', **payload}))
                parent.stdin.flush()
                reply = line(parent, cutoff)
                while reply.startswith(b'FIXTURE_SUPERVISOR_PROFILE='):
                    print(reply.decode('ascii').strip(), flush=True)
                    reply = line(parent, cutoff)
                require(reply.startswith(b'FIXTURE_SUPERVISOR_PROJECTION='))
                self.process.stdin.write(packet(json.loads(reply.split(b'=', 1)[1])))
                self.process.stdin.flush()
            elif raw.startswith(b'SUPERVISOR_DECISIONS='):
                data = json.loads(raw.split(b'=', 1)[1])
                require(
                    set(data)
                    == (
                        {'wire', 'nonce', 'teardown_ms', 'role_reads'}
                        if self.role_launch is not None
                        else {'wire', 'nonce', 'teardown_ms'}
                    )
                )
                parent.stdin.write(packet(data))
                parent.stdin.flush()
                print(
                    f'ACTUAL_PRODUCTION_DECISION_SUPERVISOR=PASS; exact teardown_ms={data["teardown_ms"]}; remaining={cutoff - time.monotonic():.3f}s',
                    flush=True,
                )
                return
            elif raw.startswith(
                (
                    b'REMOTE_PREFLIGHT_STAGE_',
                    b'CURRENT_RUNTIME_DECISION_DELIVERY=PASS',
                    b'SUPERVISOR_FIXTURE_STAGE=',
                    b'SUPERVISOR_FIXTURE_EXCEPTION=',
                    b'FIXTURE_ACTUAL_MEASUREMENT_WRITER=PASS',
                )
            ):
                print(raw.decode('ascii').strip(), flush=True)
            else:
                print('SUPERVISOR_UNEXPECTED_OUTPUT_LENGTH=' + str(len(raw)), flush=True)
                raise ValueError('Unexpected production supervisor fixture output')

    def role_request(self, request, parent):
        require(
            self.role_launch is not None and self.ready and self.process is not None and self.process.stdin is not None
        )
        cutoff = time.monotonic() + 95
        if 'deadline' in request:
            cutoff = min(
                cutoff,
                time.monotonic()
                + max(0, (datetime.fromisoformat(request['deadline']) - datetime.now(UTC)).total_seconds()),
            )
        self.process.stdin.write(packet(request))
        self.process.stdin.flush()
        while True:
            raw = line(self.process, cutoff)
            if raw.startswith(b'SUPERVISOR_ROLE_RESULT='):
                require(parent.stdin is not None)
                parent.stdin.write(packet(json.loads(raw.split(b'=', 1)[1])))
                parent.stdin.flush()
                return
            require(
                raw.startswith(
                    (
                        b'REMOTE_PREFLIGHT_STAGE_',
                        b'ACTUAL_FIXTURE_NATIVE_RESULT_KEY_TRANSPORT=PASS',
                        b'FIXTURE_OWNER_PIPE_PROFILE=',
                        b'FIXTURE_OWNER_PIPE_EXCEPTION=',
                        b'SUPERVISOR_FIXTURE_EXCEPTION=',
                    )
                )
            )
            print(raw.decode('ascii').strip(), flush=True)

    def guard(self, cutoff=None):
        require(self.ready and self.process is not None and self.process.stdin is not None)
        self.process.stdin.write(packet({'kind': 'current'}))
        self.process.stdin.flush()
        deadline = time.monotonic() + 15
        if cutoff is not None:
            deadline = min(deadline, cutoff)
        raw = line(self.process, deadline)
        require(raw.startswith(b'SUPERVISOR_CURRENT=') and json.loads(raw.split(b'=', 1)[1]) == {'current': True})

    def close(self):
        clean = True
        if self.process is not None:
            try:
                if self.process.poll() is None and self.process.stdin is not None:
                    self.process.stdin.write(packet({'kind': 'close'}))
                    self.process.stdin.flush()
                    cutoff = time.monotonic() + 25
                    while True:
                        raw = line(self.process, cutoff).strip()
                        if raw == b'FIXTURE_SUPERVISOR_CLEANED':
                            break
                        require(raw.startswith((b'FIXTURE_OWNER_PIPE_PROFILE=', b'FIXTURE_OWNER_PIPE_EXCEPTION=')))
                        print(raw.decode('ascii'), flush=True)
                    require(self.process.wait(timeout=10) == 0)
                elif self.process.returncode != 0:
                    clean = False
            except Exception:
                clean = False
                if self.process.poll() is None:
                    self.process.kill()
                    self.process.wait(timeout=5)
        try:
            row = subprocess.run(
                ['docker', 'inspect', '--type', 'container', self.name], capture_output=True, text=True, timeout=15
            )
            if row.returncode == 0:
                info = json.loads(row.stdout)[0]
                require(info['Config']['Labels']['org.kaori.qa.temporary'] == self.project)
                require(docker('rm', '-f', info['Id']) == info['Id'])
        except Exception:
            clean = False
        try:
            if self.launch:
                require(not docker('ps', '-aq', '--filter', 'label=kaori.result.launch-nonce=' + self.launch))
        except Exception:
            clean = False
        try:
            if self.worker is not None:
                info = json.loads(docker('inspect', '--type', 'container', self.worker))[0]
                require(
                    info['Id'] == self.worker and info['Config']['Labels']['org.kaori.qa.temporary'] == self.project
                )
                require(info['Config']['Entrypoint'] == ['sleep'] and info['HostConfig']['NetworkMode'] == 'none')
                require(docker('rm', '-f', self.worker) == self.worker)
        except Exception:
            clean = False
        for volume in reversed(self.made):
            try:
                require(
                    docker('volume', 'inspect', '--format', '{{index .Labels "org.kaori.qa.temporary"}}', volume)
                    == self.project
                )
                require(not docker('ps', '-aq', '--filter', 'volume=' + volume))
                require(docker('volume', 'rm', volume) == volume)
            except Exception:
                clean = False
        require(clean)
        print('ACTUAL_PRODUCTION_SUPERVISOR_FIXTURE_CLEANUP=PASS', flush=True)
