"""Explicit disposable provider-native JWT qualification (#5605/#5606).

Run on a trusted Docker host with Python and OpenSSL. Never targets an
existing container or provider. The exact locally available image runs
with isolated loopback, in-memory storage and synthetic credentials.
No application imports, existing deployment mounts, root custody,
repository secrets, or provider endpoints are consumed.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4

IMAGE = 'docker.io/openbao/openbao@sha256:ba4b133eb9586630024e71a617e66f37f29cc3534cdd46a6233e098ceded8dc9'
FIXTURE_WORKSPACE = '/run/kaori-native-jwt-fixture'
FIXTURE_BOOT = (
    'umask 077; workspace=$(mktemp -d "$2/config.XXXXXXXX"); '
    'printf "%s" "$1" > "$workspace/native.hcl"; exec bao server -config="$workspace/native.hcl"'
)
CONFIG = """
disable_mlock = true
api_addr = "http://127.0.0.1:8200"
storage "inmem" {}
listener "tcp" {
  address = "127.0.0.1:8200"
  tls_disable = true
}
"""


def require(condition, stage):
    if not condition:
        raise ValueError(stage)


def run(args, data=b'', timeout=30):
    return subprocess.run(args, input=data, capture_output=True, timeout=timeout, check=False)


def checked(args, stage, data=b''):
    result = run(args, data)
    require(result.returncode == 0, stage)
    return result.stdout


def encode(value):
    return base64.urlsafe_b64encode(value).rstrip(b'=')


def encoded_json(value):
    return encode(json.dumps(value, separators=(',', ':'), sort_keys=True).encode('ascii'))


def assertion(key, cluster, scope, *, expired=False):
    now = int(time.time()) - (120 if expired else 0)
    subject = f'urn:kaori:operator:{cluster}:{scope}'
    claims = {
        'iss': subject,
        'sub': subject,
        'aud': f'urn:kaori:openbao:{cluster}:{scope}',
        'iat': now,
        'nbf': now,
        'exp': now + 60,
        'jti': str(uuid4()),
        'kaori_cluster': cluster,
        'kaori_authority': scope,
    }
    body = encoded_json({'alg': 'RS256', 'typ': 'JWT'}) + b'.' + encoded_json(claims)
    signature = checked(['openssl', 'dgst', '-sha256', '-sign', str(key)], 'JWT_SIGN', body)
    return (body + b'.' + encode(signature)).decode('ascii')


def main():
    cid = None
    stage = 'LOCAL_IMAGE'
    try:
        checked(['docker', 'image', 'inspect', IMAGE], stage)
        stage = 'DISPOSABLE_CONTAINER'
        launch = run(
            [
                'docker',
                'run',
                '-d',
                '--rm',
                '--pull',
                'never',
                '--network',
                'none',
                '--read-only',
                '--tmpfs',
                f'{FIXTURE_WORKSPACE}:rw,noexec,nosuid,nodev,size=32m,mode=1777',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--entrypoint',
                '/bin/sh',
                IMAGE,
                '-ec',
                FIXTURE_BOOT,
                'fixture',
                CONFIG,
                FIXTURE_WORKSPACE,
            ]
        )
        require(launch.returncode == 0, stage)
        candidate_id = launch.stdout.decode('ascii').strip()
        require(re.fullmatch(r'[a-f0-9]{64}', candidate_id) is not None, stage)
        cid = candidate_id
        row = json.loads(checked(['docker', 'inspect', '--type', 'container', cid], stage))[0]
        require(
            row['HostConfig']['NetworkMode'] == 'none'
            and not row['HostConfig']['Privileged']
            and not row['HostConfig'].get('PortBindings')
            and all(mount['Type'] != 'bind' for mount in row['Mounts']),
            stage,
        )
        require(checked(['docker', 'exec', cid, 'id', '-u'], stage).strip() != b'0', stage)

        def bao(args, token='', payload=b''):
            # The synthetic token is supplied only via stdin, never an argv,
            # Docker env configuration, persisted token helper or console.
            return run(
                [
                    'docker',
                    'exec',
                    '-i',
                    cid,
                    '/bin/sh',
                    '-ec',
                    'IFS= read -r BAO_TOKEN; export BAO_TOKEN; export BAO_ADDR=http://127.0.0.1:8200; '
                    'unset VAULT_TOKEN VAULT_ADDR BAO_NAMESPACE VAULT_NAMESPACE; exec bao "$@"',
                    'fixture',
                    *args,
                ],
                token.encode('ascii') + b'\n' + payload,
            )

        def command(args, token='', payload=b'', *, expect_json=False):
            result = bao(args, token, payload)
            require(result.returncode == 0, stage)
            return json.loads(result.stdout) if expect_json else None

        def write(path, values, token='', *, expect_json=False):
            return command(
                ['write', '-format=json', path, '-'], token, json.dumps(values).encode('ascii'), expect_json=expect_json
            )

        def denied(args, token='', payload=b'', *, acl=False):
            result = bao(args, token, payload)
            require(
                result.returncode != 0
                and re.search(
                    rb'Code:\s*403\b' if acl else rb'Code:\s*(400|403)\b',
                    result.stderr,
                )
                is not None,
                stage,
            )

        stage = 'PINNED_PROVIDER'
        deadline = time.monotonic() + 30
        while True:
            status = bao(['status', '-format=json'])
            if status.returncode in (0, 2):
                health = json.loads(status.stdout)
                if health.get('initialized') is False and health.get('sealed') is True:
                    break
            require(time.monotonic() < deadline, stage)
            time.sleep(1)
        require(health.get('version') == '2.7.3', stage)
        print('PINNED_PROVIDER=PASS', flush=True)
        stage = 'SYNTHETIC_INIT'
        init = command(['operator', 'init', '-key-shares=1', '-key-threshold=1', '-format=json'], expect_json=True)
        root = init['root_token']
        write('sys/unseal', {'key': init['unseal_keys_b64'][0]})
        health = command(['status', '-format=json'], expect_json=True)
        require(health.get('sealed') is False and health.get('initialized') is True, stage)
        cluster = health['cluster_id']

        with tempfile.TemporaryDirectory(prefix='kaori-jwt-fixture-') as directory:
            keys = {}
            stage = 'JWT_ENROLLMENT'
            for scope in ('report', 'archive'):
                key = Path(directory) / (scope + '.pem')
                key.touch(mode=0o600)
                checked(
                    ['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072', '-out', str(key)],
                    stage,
                )
                public = checked(['openssl', 'pkey', '-in', str(key), '-pubout'], stage).decode('ascii')
                keys[scope] = key
                mount = f'kaori-runtime-{scope}-jwt'
                policy = f'kaori-runtime-{scope}-issuer-candidate'
                role = f'auth/kaori-{scope}-approle/role/kaori-{scope}-runtime'
                rules = (
                    ('auth/token/lookup-self', 'read'),
                    ('auth/token/revoke-self', 'update'),
                    (role, 'read'),
                    (role + '/secret-id', 'update'),
                    (role + '/secret-id/lookup', 'update'),
                    (role + '/secret-id-accessor/lookup', 'update'),
                )
                hcl = '\n'.join(f'path "{path}" {{ capabilities = ["{cap}"] }}' for path, cap in rules)
                command(['policy', 'write', policy, '-'], root, hcl.encode('ascii'))
                command(['auth', 'enable', '-path=' + mount, 'jwt'], root)
                issuer = f'urn:kaori:operator:{cluster}:{scope}'
                write(
                    f'auth/{mount}/config',
                    {
                        'jwt_validation_pubkeys': [public],
                        'jwt_supported_algs': ['RS256'],
                        'bound_issuer': issuer,
                    },
                    root,
                )
                write(
                    f'auth/{mount}/role/operator',
                    {
                        'role_type': 'jwt',
                        'user_claim': 'sub',
                        'bound_subject': issuer,
                        'bound_audiences': [f'urn:kaori:openbao:{cluster}:{scope}'],
                        'bound_claims': {'kaori_cluster': cluster, 'kaori_authority': scope},
                        'bound_claims_type': 'string',
                        'expiration_leeway': -1,
                        'not_before_leeway': -1,
                        'clock_skew_leeway': -1,
                        'token_policies': [policy],
                        'token_no_default_policy': True,
                        'token_type': 'batch',
                        'token_ttl': 300,
                        'token_max_ttl': 300,
                        'token_period': 0,
                        'token_num_uses': 0,
                    },
                    root,
                )
            print('JWT_ENROLLMENT=PASS', flush=True)
            # Configure only synthetic isolated AppRoles. No KAORI runtime
            # policy or credential is read from an existing deployment.
            stage = 'SYNTHETIC_APPROLE'
            for scope in ('report', 'archive'):
                command(['auth', 'enable', '-path=kaori-' + scope + '-approle', 'approle'], root)
                write(
                    f'auth/kaori-{scope}-approle/role/kaori-{scope}-runtime',
                    {
                        'bind_secret_id': True,
                        'secret_id_ttl': 86400,
                        'secret_id_num_uses': 0,
                        'token_no_default_policy': True,
                        'token_type': 'batch',
                        'token_ttl': 300,
                        'token_max_ttl': 300,
                    },
                    root,
                )

            def login(scope):
                auth = write(
                    f'auth/kaori-runtime-{scope}-jwt/login',
                    {
                        'role': 'operator',
                        'jwt': assertion(keys[scope], cluster, scope),
                    },
                    expect_json=True,
                )['auth']
                require(
                    auth['policies'] == [f'kaori-runtime-{scope}-issuer-candidate']
                    and auth['renewable'] is False
                    and 0 < auth['lease_duration'] <= 300,
                    stage,
                )
                return auth['client_token']

            stage = 'JWT_LOGIN_AND_DENIAL'
            token = login('report')
            lookup = command(['token', 'lookup', '-format=json'], token, expect_json=True)['data']
            require(
                lookup['policies'] == ['kaori-runtime-report-issuer-candidate']
                and lookup.get('identity_policies') in (None, [])
                and lookup['renewable'] is False
                and 0 < lookup['ttl'] <= 300,
                stage,
            )
            for key, target_cluster, expired in (
                (keys['archive'], cluster, False),
                (keys['report'], str(uuid4()), False),
                (keys['report'], cluster, True),
            ):
                denied(
                    ['write', '-format=json', 'auth/kaori-runtime-report-jwt/login', '-'],
                    payload=json.dumps(
                        {
                            'role': 'operator',
                            'jwt': assertion(key, target_cluster, 'report', expired=expired),
                        }
                    ).encode('ascii'),
                )
            denied(
                ['write', '-format=json', 'auth/kaori-archive-approle/role/kaori-archive-runtime/secret-id', '-'],
                token,
                b'{}',
                acl=True,
            )
            denied(
                [
                    'write',
                    '-format=json',
                    'auth/kaori-report-approle/role/kaori-report-runtime/secret-id-accessor/destroy',
                    '-',
                ],
                token,
                b'{"secret_id_accessor":"synthetic-nonexistent"}',
                acl=True,
            )
            print('JWT_LOGIN_AND_DENIAL=PASS', flush=True)

            stage = 'NATIVE_ISSUE_AND_LOOKUP'
            role = 'auth/kaori-report-approle/role/kaori-report-runtime'
            ref = uuid4().hex + uuid4().hex
            metadata = {'kaori_consumer': 'report-worker', 'kaori_delivery_ref': ref}
            issued = write(role + '/secret-id', {'metadata': json.dumps(metadata)}, token, expect_json=True)['data']
            observed = write(
                role + '/secret-id-accessor/lookup',
                {
                    'secret_id_accessor': issued['secret_id_accessor'],
                },
                token,
                expect_json=True,
            )['data']
            require(
                observed['secret_id_accessor'] == issued['secret_id_accessor']
                and observed['metadata'] == metadata
                and observed['secret_id_ttl'] == 86400,
                stage,
            )
            print('NATIVE_ISSUE_AND_LOOKUP=PASS', flush=True)

            stage = 'ACTUAL_TOKEN_EXPIRY'
            print('ACTUAL_TOKEN_EXPIRY=RUNNING (native TTL, no clock or TTL modification)', flush=True)
            deadline = time.monotonic() + 315
            while True:
                result = bao(['token', 'lookup', '-format=json'], token)
                if result.returncode != 0:
                    require(re.search(rb'Code:\s*(400|403)\b', result.stderr) is not None, stage)
                    break
                require(time.monotonic() < deadline, stage)
                time.sleep(5)
            stage = 'FRESH_LOGIN_AFTER_EXPIRY'
            fresh = login('report')
            require(fresh != token, stage)
            command(['token', 'lookup', '-format=json'], fresh, expect_json=True)
            print('ACTUAL_TOKEN_EXPIRY=PASS', flush=True)
            print('FRESH_LOGIN_AFTER_EXPIRY=PASS', flush=True)
        stage = 'CLEANUP'
        checked(['docker', 'rm', '-f', cid], stage)
        cid = None
        print('DISPOSABLE_JWT_QUALIFICATION=PASS', flush=True)
        return 0
    except Exception:
        print(f'DISPOSABLE_JWT_QUALIFICATION=FAIL stage={stage}', flush=True)
        return 1
    finally:
        if cid is not None:
            # Only the ID returned by this invocation is ever removed.
            result = run(['docker', 'rm', '-f', cid])
            if result.returncode != 0:
                print('DISPOSABLE_CONTAINER_CLEANUP=FAILED; inspect isolated fixture locally', flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
