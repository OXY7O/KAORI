"""Disposable native certificate Auto-Auth and Proxy qualification (#5756).

Only synthetic material, no existing provider, deployment mounts or credentials.
Run from the trusted local Docker host with Python and OpenSSL.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

from scripts.devcontainer.qualify_runtime_workload_native import IMAGE, checked, require, run

DIRECT = 'https://127.0.0.1:8200'
PROXY = 'http://127.0.0.1:8100'
PRIVATE = '/tmp/kaori-proxy-fixture'
TTL = 30
MAX_TTL = 90
SERVER_CONFIG = '''
disable_mlock = true
api_addr = "https://127.0.0.1:8200"
storage "inmem" {}
listener "tcp" {
  address = "127.0.0.1:8200"
  tls_cert_file = "/tmp/kaori-proxy-fixture/server.crt"
  tls_key_file = "/tmp/kaori-proxy-fixture/server.key"
  tls_client_ca_file = "/tmp/kaori-proxy-fixture/ca.crt"
  tls_disable_client_certs = false
}
'''
PROXY_CONFIG = '''
vault {
  address = "https://127.0.0.1:8200"
  ca_cert = "/tmp/kaori-proxy-fixture/ca.crt"
}
auto_auth {
  method "cert" {
    mount_path = "auth/fixture-cert"
    config = {
      name = "reader"
      ca_cert = "/tmp/kaori-proxy-fixture/ca.crt"
      client_cert = "/tmp/kaori-proxy-fixture/reader.crt"
      client_key = "/tmp/kaori-proxy-fixture/reader.key"
      reload = true
    }
  }
}
api_proxy {
  use_auto_auth_token = "force"
}
listener "tcp" {
  address = "127.0.0.1:8100"
  tls_disable = true
}
'''
POLICY = '''
path "fixture/data/allowed" { capabilities = ["read"] }
path "auth/token/lookup-self" { capabilities = ["read"] }
path "auth/token/renew-self" { capabilities = ["update"] }
'''


def generate_certificates(directory: Path) -> None:
    """Synthetic independent issuer; only public CA and leaves reach fixture."""
    ca_key = directory / 'ca.key'
    ca_cert = directory / 'ca.crt'
    checked(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
             '-keyout', str(ca_key), '-out', str(ca_cert), '-days', '1',
             '-subj', '/CN=KAORI disposable issuer',
             '-addext', 'basicConstraints=critical,CA:TRUE',
             '-addext', 'keyUsage=critical,keyCertSign,cRLSign'], 'SYNTHETIC_CA')
    for name in ('server', 'reader', 'wrong'):
        key = directory / f'{name}.key'
        csr = directory / f'{name}.csr'
        cert = directory / f'{name}.crt'
        extensions = directory / f'{name}.ext'
        usage = 'serverAuth' if name == 'server' else 'clientAuth'
        extensions.write_text('basicConstraints=critical,CA:FALSE\n'
                              'keyUsage=critical,digitalSignature,keyEncipherment\n'
                              f'extendedKeyUsage={usage}\n'
                              + ('subjectAltName=IP:127.0.0.1\n' if name == 'server' else ''),
                              encoding='ascii')
        checked(['openssl', 'req', '-new', '-newkey', 'rsa:2048', '-nodes',
                 '-keyout', str(key), '-out', str(csr), '-subj', f'/CN=fixture-{name}'], 'SYNTHETIC_LEAF')
        checked(['openssl', 'x509', '-req', '-in', str(csr), '-CA', str(ca_cert), '-CAkey', str(ca_key),
                 '-CAcreateserial', '-out', str(cert), '-days', '1', '-extfile', str(extensions)], 'SYNTHETIC_SIGN')
        purpose = 'sslserver' if name == 'server' else 'sslclient'
        checked(['openssl', 'verify', '-purpose', purpose, '-CAfile', str(ca_cert), str(cert)], 'SYNTHETIC_VERIFY')


def qualified_container(row: dict) -> bool:
    host = row['HostConfig']
    return (host['NetworkMode'] == 'none' and not host['Privileged']
            and host['ReadonlyRootfs'] and not host.get('PortBindings')
            and all(mount['Type'] != 'bind' for mount in row['Mounts']))


def main() -> int:
    cid = None
    stage = 'LOCAL_DOCKER'
    try:
        require(not os.getenv('DOCKER_HOST') and not os.getenv('DOCKER_TLS_VERIFY'), stage)
        endpoint = checked(['docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'], stage)
        require(endpoint.strip().startswith(b'unix:///'), stage)
        stage = 'LOCAL_PINNED_IMAGE'
        checked(['docker', 'image', 'inspect', IMAGE], stage)
        stage = 'DISPOSABLE_CONTAINER'
        launch = checked(['docker', 'run', '-d', '--rm', '--pull', 'never', '--network', 'none',
                          '--read-only', '--tmpfs', '/tmp:rw,noexec,nosuid,size=32m', '--cap-drop', 'ALL',
                          '--security-opt', 'no-new-privileges:true', '--entrypoint', '/bin/sh', IMAGE,
                          '-ec', 'while :; do sleep 60; done'], stage)
        candidate = launch.decode('ascii').strip()
        require(re.fullmatch(r'[a-f0-9]{64}', candidate) is not None, stage)
        cid = candidate
        row = json.loads(checked(['docker', 'inspect', '--type', 'container', cid], stage))[0]
        require(qualified_container(row), stage)
        require(checked(['docker', 'exec', cid, 'id', '-u'], stage).strip() != b'0', stage)
        checked(['docker', 'exec', cid, '/bin/sh', '-ec', f'umask 077; mkdir {PRIVATE}'], stage)

        def put(name, value):
            checked(['docker', 'exec', '-i', cid, '/bin/sh', '-ec',
                     'umask 077; cat > "$1"', 'fixture', f'{PRIVATE}/{name}'], stage, value)

        def bao(args, token='', payload=b'', *, proxy=False, wrong=False):
            # Synthetic token and payload only over stdin; no persistent token helper.
            address = PROXY if proxy else DIRECT
            command = ('IFS= read -r BAO_TOKEN; export BAO_TOKEN; export BAO_ADDR="$1"; shift; '
                       'unset VAULT_TOKEN VAULT_ADDR BAO_NAMESPACE VAULT_NAMESPACE BAO_CLIENT_CERT BAO_CLIENT_KEY; '
                       f'export BAO_CACERT={PRIVATE}/ca.crt; export BAO_MAX_RETRIES=0; ')
            if wrong:
                command += f'export BAO_CLIENT_CERT={PRIVATE}/wrong.crt BAO_CLIENT_KEY={PRIVATE}/wrong.key; '
            return run(['docker', 'exec', '-i', cid, '/bin/sh', '-ec', command + 'exec bao "$@"',
                        'fixture', address, *args], token.encode('ascii') + b'\n' + payload)

        def command(args, token='', payload=b'', *, proxy=False, expect_json=False):
            result = bao(args, token, payload, proxy=proxy)
            require(result.returncode == 0, stage)
            return json.loads(result.stdout) if expect_json else None

        def write(path, values, token='', *, expect_json=False):
            return command(['write', '-format=json', path, '-'], token,
                           json.dumps(values).encode('ascii'), expect_json=expect_json)

        def denied(result):
            require(result.returncode != 0 and re.search(rb'Code:\s*(400|403)\b', result.stderr) is not None, stage)

        stage = 'SYNTHETIC_CERTIFICATES'
        with tempfile.TemporaryDirectory(prefix='kaori-proxy-fixture-') as temp:
            directory = Path(temp)
            generate_certificates(directory)
            for name in ('ca.crt', 'server.crt', 'server.key', 'reader.crt', 'reader.key', 'wrong.crt', 'wrong.key'):
                put(name, (directory / name).read_bytes())
            reader_cert = (directory / 'reader.crt').read_text(encoding='ascii')
        put('server.hcl', SERVER_CONFIG.encode('ascii'))
        put('proxy.hcl', PROXY_CONFIG.encode('ascii'))
        stage = 'PINNED_TLS_PROVIDER'
        checked(['docker', 'exec', '-d', cid, '/bin/sh', '-ec',
                 f'exec bao server -config={PRIVATE}/server.hcl >{PRIVATE}/server.log 2>&1'], stage)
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
        print('PINNED_TLS_PROVIDER=PASS', flush=True)
        stage = 'SCOPED_CERT_ENROLLMENT'
        init = command(['operator', 'init', '-key-shares=1', '-key-threshold=1', '-format=json'], expect_json=True)
        root = init['root_token']
        write('sys/unseal', {'key': init['unseal_keys_b64'][0]})
        del init
        command(['secrets', 'enable', '-path=fixture', 'kv-v2'], root)
        for scope in ('allowed', 'denied'):
            write(f'fixture/data/{scope}', {'data': {'value': 'synthetic-' + scope}}, root)
        command(['policy', 'write', 'fixture-reader', '-'], root, POLICY.encode('ascii'))
        command(['auth', 'enable', '-path=fixture-cert', 'cert'], root)
        write('auth/fixture-cert/certs/reader', {
            'certificate': reader_cert, 'token_policies': ['fixture-reader'],
            'token_no_default_policy': True, 'token_type': 'service',
            'token_ttl': TTL, 'token_max_ttl': MAX_TTL, 'token_explicit_max_ttl': MAX_TTL,
        }, root)
        denied(bao(['write', '-format=json', 'auth/fixture-cert/login', '-'],
                   payload=b'{"name":"reader"}', wrong=True))
        print('WRONG_CERTIFICATE_DENIED=PASS', flush=True)
        stage = 'NATIVE_PROXY'
        checked(['docker', 'exec', '-d', cid, '/bin/sh', '-ec',
                 f'exec bao proxy -config={PRIVATE}/proxy.hcl >{PRIVATE}/proxy.log 2>&1'], stage)

        def lookup(previous=None):
            deadline = time.monotonic() + 60
            while True:
                result = bao(['read', '-format=json', 'auth/token/lookup-self'], proxy=True)
                if result.returncode == 0:
                    data = json.loads(result.stdout)['data']
                    if previous is None or data.get('accessor') != previous:
                        require(data.get('policies') == ['fixture-reader'] and data.get('renewable') is True
                                and 0 < data.get('ttl', 0) <= TTL and bool(data.get('accessor')), stage)
                        return data['accessor']
                require(time.monotonic() < deadline, stage)
                time.sleep(1)

        accessor = lookup()
        data = command(['read', '-format=json', 'fixture/data/allowed'], proxy=True, expect_json=True)
        require(data['data']['data'] == {'value': 'synthetic-allowed'}, stage)
        # Even supplying the synthetic root token cannot override the proxy's role.
        denied(bao(['read', '-format=json', 'fixture/data/denied'], root, proxy=True))
        denied(bao(['read', '-format=json', 'sys/auth'], root, proxy=True))
        print('SCOPED_FORCED_AUTO_AUTH=PASS', flush=True)
        stage = 'NATIVE_RENEWAL'
        time.sleep(TTL + 5)
        require(lookup() == accessor, stage)
        print('NATIVE_TOKEN_RENEWAL=PASS', flush=True)
        stage = 'NATIVE_REAUTHENTICATION'
        write('auth/token/revoke-accessor', {'accessor': accessor}, root)
        denied(bao(['write', '-format=json', 'auth/token/lookup-accessor', '-'], root,
                   json.dumps({'accessor': accessor}).encode('ascii')))
        require(lookup(previous=accessor) != accessor, stage)
        data = command(['read', '-format=json', 'fixture/data/allowed'], proxy=True, expect_json=True)
        require(data['data']['data'] == {'value': 'synthetic-allowed'}, stage)
        print('NATIVE_TOKEN_REAUTHENTICATION=PASS', flush=True)
        stage = 'CLEANUP'
        checked(['docker', 'rm', '-f', cid], stage)
        cid = None
        print('DISPOSABLE_PROXY_QUALIFICATION=PASS', flush=True)
        return 0
    except Exception:
        print(f'DISPOSABLE_PROXY_QUALIFICATION=FAIL stage={stage}', flush=True)
        return 1
    finally:
        if cid is not None:
            try:
                result = run(['docker', 'rm', '-f', cid])
                if result.returncode != 0:
                    print('DISPOSABLE_CONTAINER_CLEANUP=FAILED; inspect isolated fixture locally', flush=True)
            except Exception:
                print('DISPOSABLE_CONTAINER_CLEANUP=FAILED; inspect isolated fixture locally', flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
