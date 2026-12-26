"""Explicit disposable native JWT+Transit worker custody smoke (#6460).

Use locally cached pinned OpenBao and a development fixture image. Every
identity, root, token and Transit key is generated only for this disposable
provider. Actual TLS/native ACL and the source controller's custody port are
exercised; no production credentials, existing provider or target hosts.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4

IMAGE = 'docker.io/openbao/openbao@sha256:ba4b133eb9586630024e71a617e66f37f29cc3534cdd46a6233e098ceded8dc9'
MATERIAL = '/fixture'
PURPOSES = ('review', 'measurement')
CONFIG = """
disable_mlock = true
api_addr = "https://secret-store:8200"
storage "inmem" {}
listener "tcp" {
  address = "0.0.0.0:8200"
  tls_cert_file = "/fixture-tls/server.crt"
  tls_key_file = "/fixture-tls/server.key"
}
"""


def require(condition, stage):
    if not condition:
        raise ValueError(stage)


def run(args, data=b'', timeout=45):
    return subprocess.run(args, input=data, capture_output=True, timeout=timeout, check=False)


def checked(args, stage, data=b''):
    result = run(args, data)
    require(result.returncode == 0, stage)
    return result.stdout


def enroll():
    from cryptography.hazmat.primitives import serialization

    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        worker_custody_contract,
        worker_custody_enrollment,
        worker_custody_policy,
    )

    m = json.loads(Path(MATERIAL + '/metadata.json').read_text())
    result = {}
    for purpose in PURPOSES:
        public_key = serialization.load_pem_public_key(Path(MATERIAL + '/' + purpose + '.pub').read_bytes())
        enrollment = worker_custody_enrollment(
            project=m['project'],
            purpose=purpose,
            cluster_id=m['cluster'],
            public_key=public_key,
        )
        result[purpose] = {
            'mount': enrollment.mount,
            'role': enrollment.role,
            'config': enrollment.config,
            'role_config': enrollment.role_config,
            'contract': worker_custody_contract(m['project'], purpose),
            'hcl': worker_custody_policy(m['project'], purpose),
        }
    print(json.dumps(result))


def sign(purpose):
    from dataclasses import replace
    from datetime import UTC, datetime

    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        acquire_worker_custody_token,
        worker_custody_contract,
    )
    from scripts.devcontainer.worker_authority_custody import OpenBaoWorkerCustody
    from tests.integrations import test_worker_authority_controller_6460 as fixture

    m = json.loads(Path(MATERIAL + '/metadata.json').read_text())
    fixture.NOW = datetime.now(UTC)
    h = fixture.Harness()
    h.policy = replace(
        h.policy,
        project=m['project'],
        review_root=bytes.fromhex(m['pins']['review']),
        runtime_root=bytes.fromhex(m['pins']['measurement']),
    )
    # Existing controller requires actual paired mount metadata. This provider
    # smoke is about the native custody port; paired mount QA is separately real.
    old = fixture.PROJECT
    new = m['project']

    def remap(value):
        if isinstance(value, dict):
            return {k: remap(v) for k, v in value.items()}
        if isinstance(value, list):
            return [remap(v) for v in value]
        if isinstance(value, str):
            return value.replace(old, new)
        return value

    h.deployment = replace(h.deployment, volume=remap(h.deployment.volume), consumers=remap(h.deployment.consumers))
    approved = []

    def authorize(policy, requested_purpose, statement):
        payload = json.loads(statement)
        if policy != h.policy or requested_purpose != purpose or payload['selector'] != h.observation.selector:
            return False
        approved.append(statement)
        return True

    port = OpenBaoWorkerCustody(
        policy=h.policy,
        cluster_id=m['cluster'],
        purpose=purpose,
        key_version=1,
        workload_public_sha256=m['workload_pins'][purpose],
        authorize_statement=authorize,
        clock=lambda: datetime.now(UTC),
    )
    controller = h.controller()
    if purpose == 'review':
        controller._request_worker_review = port.sign
        result = controller.prepare_worker_review()
    else:
        measurement = fixture._source_only_measurement(h)
        controller._request_runtime_measurement = port.sign
        result = controller.prepare_runtime_measurement(lambda: measurement)
    require(result is not None and approved, 'NATIVE_CONTROLLER_SIGN')
    require(not result.execution_authorized and not result.delivery_authorized, 'NO_ACTIVATION')

    # Real native ACL must deny signing the other purpose and writing key data.
    transport, token = acquire_worker_custody_token(
        project=m['project'],
        purpose=purpose,
        cluster_id=m['cluster'],
        expected_public_sha256=m['workload_pins'][purpose],
    )
    other = 'measurement' if purpose == 'review' else 'review'
    _, _, mount, other_key = worker_custody_contract(m['project'], other)
    status, _ = transport._request(
        f'/v1/{mount}/sign/{other_key}',
        method='POST',
        token=token,
        payload={'input': base64.b64encode(b'fixture denial').decode('ascii'), 'key_version': 1},
    )
    require(status == 403, 'CROSS_PURPOSE_SIGN_DENIED')
    _, _, mount, key = worker_custody_contract(m['project'], purpose)
    status, _ = transport._request(f'/v1/{mount}/keys/{key}/rotate', method='POST', token=token, payload={})
    require(status == 403, 'KEY_LIFECYCLE_DENIED')
    status, _ = transport._request('/v1/sys/mounts', token=token)
    require(status == 403, 'PROVIDER_ADMIN_DENIED')
    # The port refuses a statement without exact independent authorization.
    denied = OpenBaoWorkerCustody(
        policy=h.policy,
        cluster_id=m['cluster'],
        purpose=purpose,
        key_version=1,
        workload_public_sha256=m['workload_pins'][purpose],
        authorize_statement=lambda *_: False,
        clock=lambda: datetime.now(UTC),
    )
    try:
        denied.sign(approved[0])
    except ValueError:
        pass
    else:
        raise ValueError('UNAUTHORIZED_STATEMENT_ACCEPTED')
    print('NATIVE_' + purpose.upper() + '_CUSTODY=PASS')


def host(tool_image):
    checked(['docker', 'image', 'inspect', IMAGE], 'PINNED_PROVIDER')
    checked(['docker', 'image', 'inspect', tool_image], 'FIXTURE_TOOL_IMAGE')
    tag = uuid4().hex[:16]
    network = 'kaori-worker-custody-fixture-' + tag
    provider = None
    source = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory(prefix='kaori-worker-native-custody.') as directory:
        root = Path(directory)
        tls = root / 'tls'
        tls.mkdir(mode=0o755)
        public = root / 'public'
        public.mkdir(mode=0o755)
        identities = root / 'identities'
        identities.mkdir(mode=0o700)
        root.chmod(0o755)
        stage = 'TLS_FIXTURE'
        checked(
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
            stage,
        )
        # Only this ephemeral TLS pair is mounted in the disposable provider.
        (tls / 'server.key').chmod(0o644)
        (tls / 'server.crt').chmod(0o644)
        os.chmod(tls, 0o755)
        checked(['docker', 'network', 'create', '--internal', network], 'CREATE_ISOLATED_NETWORK')
        try:
            stage = 'DISPOSABLE_PROVIDER'
            provider = (
                checked(
                    [
                        'docker',
                        'run',
                        '-d',
                        '--rm',
                        '--pull',
                        'never',
                        '--network',
                        network,
                        '--network-alias',
                        'secret-store',
                        '--read-only',
                        '--tmpfs',
                        '/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777',
                        '--cap-drop',
                        'ALL',
                        '--security-opt',
                        'no-new-privileges:true',
                        '--mount',
                        f'type=bind,src={tls},dst=/fixture-tls,readonly',
                        '--entrypoint',
                        '/bin/sh',
                        IMAGE,
                        '-ec',
                        'umask 077; printf "%s" "$1" > /tmp/native.hcl; exec bao server -config=/tmp/native.hcl',
                        'fixture',
                        CONFIG,
                    ],
                    stage,
                )
                .decode('ascii')
                .strip()
            )
            require(re.fullmatch(r'[a-f0-9]{64}', provider) is not None, stage)

            def bao(args, token='', payload=b''):
                result = run(
                    [
                        'docker',
                        'exec',
                        '-i',
                        provider,
                        '/bin/sh',
                        '-ec',
                        'IFS= read -r BAO_TOKEN; export BAO_TOKEN; export BAO_ADDR=https://secret-store:8200 BAO_CACERT=/fixture-tls/server.crt; unset VAULT_TOKEN VAULT_ADDR BAO_NAMESPACE VAULT_NAMESPACE; exec bao "$@"',
                        'fixture',
                        *args,
                    ],
                    token.encode('ascii') + b'\n' + payload,
                )
                return result

            def command(args, token='', payload=b'', expect_json=False):
                result = bao(args, token, payload)
                require(result.returncode == 0, stage)
                return json.loads(result.stdout) if expect_json else None

            def write(path, data, token='', expect_json=False):
                return command(
                    ['write', '-format=json', path, '-'], token, json.dumps(data).encode('ascii'), expect_json
                )

            stage = 'SYNTHETIC_INIT'
            deadline = time.monotonic() + 30
            while True:
                status = bao(['status', '-format=json'])
                if status.returncode in (0, 2) and status.stdout:
                    state = json.loads(status.stdout)
                    if state.get('initialized') is False and state.get('sealed') is True:
                        break
                require(time.monotonic() < deadline, stage)
                time.sleep(1)
            require(state.get('version') == '2.7.3', stage)
            init = command(['operator', 'init', '-key-shares=1', '-key-threshold=1', '-format=json'], expect_json=True)
            root_token = init['root_token']
            write('sys/unseal', {'key': init['unseal_keys_b64'][0]})
            health = command(['status', '-format=json'], expect_json=True)
            cluster = health['cluster_id']
            require(health['sealed'] is False, stage)
            metadata = {'project': 'kaori-dev-fresh-vscode-' + tag, 'cluster': cluster, 'pins': {}, 'workload_pins': {}}
            for purpose in PURPOSES:
                private = identities / (purpose + '.pem')
                public_key = public / (purpose + '.pub')
                checked(
                    [
                        'openssl',
                        'genpkey',
                        '-algorithm',
                        'RSA',
                        '-pkeyopt',
                        'rsa_keygen_bits:3072',
                        '-out',
                        str(private),
                    ],
                    stage,
                )
                private.chmod(0o600)
                checked(['openssl', 'pkey', '-in', str(private), '-pubout', '-out', str(public_key)], stage)
                public_key.chmod(0o644)
                der = checked(['openssl', 'pkey', '-in', str(private), '-pubout', '-outform', 'DER'], stage)
                metadata['workload_pins'][purpose] = hashlib.sha256(der).hexdigest()

            def write_metadata():
                p = public / 'metadata.json'
                p.write_text(json.dumps(metadata))
                p.chmod(0o644)

            write_metadata()
            common = [
                'docker',
                'run',
                '--rm',
                '--pull',
                'never',
                '--read-only',
                '--user',
                '1000:1000',
                '--tmpfs',
                '/tmp:rw,nosuid,nodev,size=128m',
                '-e',
                'PYTHONDONTWRITEBYTECODE=1',
                '--mount',
                f'type=bind,src={source},dst=/qa,readonly',
                '--mount',
                f'type=bind,src={public},dst=/fixture,readonly',
                '--workdir',
                '/qa',
                '--entrypoint',
                'python',
            ]
            module = 'tests.integrations.worker_authority_custody_native_6460'
            stage = 'NATIVE_JWT_ENROLLMENT'
            enrollments = json.loads(checked(common + ['--network', 'none', tool_image, '-m', module, 'enroll'], stage))
            transit = enrollments['review']['contract'][2]
            require(enrollments['measurement']['contract'][2] == transit, stage)
            command(['secrets', 'enable', '-path=' + transit, 'transit'], root_token)
            for purpose in PURPOSES:
                item = enrollments[purpose]
                authority, policy, mount, key = item['contract']
                require(mount == transit, stage)
                write(
                    f'{mount}/keys/{key}',
                    {'type': 'ed25519', 'exportable': False, 'allow_plaintext_backup': False},
                    root_token,
                )
                key_data = command(['read', '-format=json', f'{mount}/keys/{key}'], root_token, expect_json=True)[
                    'data'
                ]
                raw = base64.b64decode(key_data['keys']['1']['public_key'], validate=True)
                require(len(raw) == 32, stage)
                metadata['pins'][purpose] = raw.hex()
                command(['policy', 'write', policy, '-'], root_token, item['hcl'].encode('ascii'))
                command(['auth', 'enable', '-path=' + item['mount'], 'jwt'], root_token)
                write(f'auth/{item["mount"]}/config', item['config'], root_token)
                write(f'auth/{item["mount"]}/role/{item["role"]}', item['role_config'], root_token)
            require(metadata['pins']['review'] != metadata['pins']['measurement'], stage)
            write_metadata()
            print('ISOLATED_NATIVE_JWT_AND_DISTINCT_TRANSIT_KEYS=PASS', flush=True)
            for purpose in PURPOSES:
                stage = 'NATIVE_' + purpose.upper() + '_CONTROLLER_PORT'
                private = identities / (purpose + '.pem')
                result = checked(
                    common
                    + [
                        '--network',
                        network,
                        '--mount',
                        f'type=bind,src={tls / "server.crt"},dst=/fixture-ca.crt,readonly',
                        '--mount',
                        f'type=bind,src={private},dst=/run/kaori/worker-authority-custody/{purpose}.pem,readonly',
                        '-e',
                        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                        '-e',
                        'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
                        tool_image,
                        '-m',
                        module,
                        purpose,
                    ],
                    stage,
                )
                require(('NATIVE_' + purpose.upper() + '_CUSTODY=PASS').encode() in result, stage)
                print(result.decode('ascii').strip(), flush=True)
            print('DISPOSABLE_NATIVE_CUSTODY=PASS', flush=True)
        except Exception:
            print('DISPOSABLE_NATIVE_CUSTODY=FAIL stage=' + stage, flush=True)
            raise ValueError(stage) from None
        finally:
            if provider is not None:
                checked(['docker', 'rm', '-f', provider], 'FIXTURE_PROVIDER_CLEANUP')
            checked(['docker', 'network', 'rm', network], 'FIXTURE_NETWORK_CLEANUP')
            print('FIXTURE_CLEANED', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('host', 'enroll', 'review', 'measurement'))
    parser.add_argument('--tool-image')
    args = parser.parse_args()
    if args.mode == 'host':
        if not re.fullmatch(r'sha256:[a-f0-9]{64}', args.tool_image or ''):
            parser.error('Exact locally cached fixture tool image required.')
        host(args.tool_image)
    elif args.mode == 'enroll':
        enroll()
    else:
        sign(args.mode)


if __name__ == '__main__':
    main()
