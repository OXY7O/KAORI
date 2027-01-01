"""One in-memory, TLS-only, uniquely labelled disposable OpenBao fixture.

No existing endpoint, workload credentials, operator tokens or deployment
state. Bootstrap and unseal material remain in process memory; generated
root token goes only to the disposable create-only enrollment helper.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

from tests.integrations.combined_prepared_group_native_4800 import LABEL
from tests.integrations.combined_prepared_roles_native_4800 import docker, require
from tests.integrations.worker_authority_custody_native_6460 import CONFIG, IMAGE


class DisposableNativeProvider:
    def __init__(self, project, network, *, quorum=False):
        require(
            re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is not None
            and network == project + '_default'
        )
        self.project = project
        self.network = network
        self.directory = None
        self.cid = None
        self.root = None
        self.quorum = quorum
        self.shares = ()
        self.cluster = None
        self.image = None

    def bao(self, args, token='', payload=b''):
        require(self.cid is not None)
        return subprocess.run(
            [
                'docker',
                'exec',
                '-i',
                self.cid,
                '/bin/sh',
                '-ec',
                'IFS= read -r BAO_TOKEN; export BAO_TOKEN; export BAO_ADDR=https://secret-store:8200 BAO_CACERT=/fixture-tls/server.crt; unset VAULT_TOKEN VAULT_ADDR BAO_NAMESPACE VAULT_NAMESPACE; exec bao "$@"',
                'fixture',
                *args,
            ],
            input=token.encode('ascii') + b'\n' + payload,
            capture_output=True,
            timeout=45,
        )

    def start(self):
        require(self.directory is None and self.cid is None)
        self.image = docker('image', 'inspect', '--format', '{{.Id}}', IMAGE)
        require(re.fullmatch(r'sha256:[a-f0-9]{64}', self.image) is not None)
        self.directory = tempfile.TemporaryDirectory(prefix='kaori-disposable-v4-bao-')
        tls = Path(self.directory.name)
        result = subprocess.run(
            [
                'openssl',
                'req',
                '-x509',
                '-newkey',
                'rsa:2048',
                '-nodes',
                '-keyout',
                str(tls / 'server.key'),
                '-out',
                str(tls / 'server.crt'),
                '-days',
                '1',
                '-subj',
                '/CN=secret-store',
                '-addext',
                'subjectAltName=DNS:secret-store',
                '-addext',
                'basicConstraints=critical,CA:TRUE',
            ],
            capture_output=True,
            timeout=30,
        )
        require(result.returncode == 0)
        tls.chmod(0o755)
        for path in tls.iterdir():
            path.chmod(0o644)
        self.cid = docker(
            'run',
            '-d',
            '--pull',
            'never',
            '--network',
            self.network,
            '--network-alias',
            'secret-store',
            '--label',
            LABEL + '=' + self.project,
            '--label',
            'com.docker.compose.project=' + self.project,
            '--label',
            'com.docker.compose.service=secret-store',
            '--read-only',
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777',
            '--tmpfs',
            '/openbao/audit:rw,noexec,nosuid,nodev,size=32m,mode=1777',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--mount',
            f'type=bind,source={tls},target=/fixture-tls,readonly',
            '--entrypoint',
            '/bin/sh',
            self.image,
            '-ec',
            'umask 077; printf "%s" "$1" > /tmp/native.hcl; exec bao server -config=/tmp/native.hcl',
            'fixture',
            CONFIG,
        )
        require(re.fullmatch(r'[a-f0-9]{64}', self.cid) is not None)
        for _ in range(40):
            status = self.bao(['status', '-format=json'])
            if status.returncode in (0, 2) and status.stdout:
                state = json.loads(status.stdout)
                if state.get('initialized') is False and state.get('sealed') is True:
                    require(state.get('version') == '2.7.3')
                    break
            time.sleep(0.5)
        else:
            raise ValueError('Disposable native provider startup refused')
        count = 3 if self.quorum else 1
        result = self.bao(['operator', 'init', f'-key-shares={count}', f'-key-threshold={count}', '-format=json'])
        require(result.returncode == 0)
        generated = json.loads(result.stdout)
        self.root = generated['root_token']
        require(bool(self.root))
        shares = tuple(generated['unseal_keys_b64'])
        require(len(shares) == count)
        for share in shares:
            result = self.bao(
                ['write', '-format=json', 'sys/unseal', '-'],
                payload=json.dumps({'key': share}).encode('ascii'),
            )
            require(result.returncode == 0)
        if self.quorum:
            # Test-only memory; never serialized to output or a persistent file.
            self.shares = tuple(base64.b64decode(v, validate=True) for v in shares)
        del generated, shares
        result = self.bao(['status', '-format=json'])
        require(result.returncode == 0)
        state = json.loads(result.stdout)
        require(state.get('sealed') is False)
        self.cluster = state['cluster_id']
        require(re.fullmatch(r'[a-f0-9-]{36}', self.cluster) is not None)
        print('DISPOSABLE_V4_OPENBAO_TLS_READY=PASS', flush=True)

    @property
    def ca(self):
        require(self.directory is not None)
        return Path(self.directory.name) / 'server.crt'

    def verify_exact_signatures(self, *, result_key=False):
        # Audit records are synthetic, but never print raw provider logs.
        result = subprocess.run(
            ['docker', 'exec', self.cid, 'cat', '/openbao/audit/audit.jsonl'], capture_output=True, timeout=20
        )
        require(result.returncode == 0)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        prefix = 'kaori-runtime-authority-' + self.project.rsplit('-', 1)[-1] + '/sign/'
        expected = {prefix + 'runtime-admission', prefix + 'credential-transition'}
        requests = [
            r for r in rows if r.get('type') == 'request' and r.get('request', {}).get('path', '').startswith(prefix)
        ]
        responses = [
            r for r in rows if r.get('type') == 'response' and r.get('request', {}).get('path', '').startswith(prefix)
        ]
        require(len(requests) == 2 and {r['request']['path'] for r in requests} == expected)
        require(
            len(responses) == 2
            and {r['request']['path'] for r in responses} == expected
            and all(not r.get('error') for r in responses)
        )
        print('ACTUAL_NATIVE_V4_PURPOSE_TRANSIT_AUDIT=PASS; signatures=2', flush=True)
        if result_key:
            prefix = 'kaori-worker-authority-' + self.project.rsplit('-', 1)[-1] + '/sign/'
            expected = prefix + 'runtime-measurement'
            requests = [
                r
                for r in rows
                if r.get('type') == 'request' and r.get('request', {}).get('path', '').startswith(prefix)
            ]
            responses = [
                r
                for r in rows
                if r.get('type') == 'response' and r.get('request', {}).get('path', '').startswith(prefix)
            ]
            require(
                len(requests) == len(responses) == 1
                and requests[0]['request']['path'] == expected
                and responses[0]['request']['path'] == expected
                and not responses[0].get('error')
            )
            print('ACTUAL_NATIVE_V4_RESULT_KEY_TRANSIT_AUDIT=PASS; signatures=1', flush=True)

    def verify_exact_material_read(self, path):
        """Inspect only the generated provider audit; never expose raw records."""
        require(re.fullmatch(r'ssh-enrollment/[a-f0-9-]{36}', path) is not None)
        result = subprocess.run(
            ['docker', 'exec', self.cid, 'cat', '/openbao/audit/audit.jsonl'], capture_output=True, timeout=20
        )
        require(result.returncode == 0)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        data_path = 'kaori-automation/data/' + path
        requests = [
            r
            for r in rows
            if r.get('type') == 'request'
            and r.get('request', {}).get('path') == data_path
            and r.get('request', {}).get('operation') == 'read'
        ]
        responses = [
            r
            for r in rows
            if r.get('type') == 'response'
            and r.get('request', {}).get('path') == data_path
            and r.get('request', {}).get('operation') == 'read'
        ]
        require(len(requests) == len(responses) == 1 and not responses[0].get('error'))
        print('DISPOSABLE_V4_EXACT_NATIVE_MATERIAL_READ_AUDIT=PASS; reads=1', flush=True)

    def close(self):
        self.root = None
        self.shares = ()
        if self.cid:
            r = json.loads(docker('inspect', '--type', 'container', self.cid))[0]
            require(r['Id'] == self.cid and r['Image'] == self.image and r['Config']['Labels'][LABEL] == self.project)
            require(docker('rm', '-f', self.cid) == self.cid)
            self.cid = None
        if self.directory:
            self.directory.cleanup()
            self.directory = None
        print('DISPOSABLE_V4_OPENBAO_FIXTURE_CLEANUP=PASS', flush=True)
