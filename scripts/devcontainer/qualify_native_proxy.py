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
FIXTURE_WORKSPACE = '/run/kaori-proxy-fixture'
PRIVATE = FIXTURE_WORKSPACE + '/private'
TTL = 30
MAX_TTL = 90
SERVER_CONFIG = """
disable_mlock = true
api_addr = "https://127.0.0.1:8200"
storage "inmem" {}
listener "tcp" {
  address = "127.0.0.1:8200"
  tls_cert_file = "/run/kaori-proxy-fixture/private/server.crt"
  tls_key_file = "/run/kaori-proxy-fixture/private/server.key"
  tls_client_ca_file = "/run/kaori-proxy-fixture/private/ca.crt"
  tls_disable_client_certs = false
}
"""
PROXY_CONFIG = """
vault {
  address = "https://127.0.0.1:8200"
  ca_cert = "/run/kaori-proxy-fixture/private/ca.crt"
  retry { num_retries = -1 }
}
auto_auth {
  method "cert" {
    mount_path = "auth/fixture-cert"
    config = {
      name = "reader"
      ca_cert = "/run/kaori-proxy-fixture/private/ca.crt"
      client_cert = "/run/kaori-proxy-fixture/private/active.crt"
      client_key = "/run/kaori-proxy-fixture/private/active.key"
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
"""
POLICY = """
path "fixture/data/allowed" { capabilities = ["read"] }
path "auth/token/lookup-self" { capabilities = ["read"] }
path "auth/token/renew-self" { capabilities = ["update"] }
"""


def generate_certificates(directory: Path) -> None:
    """Synthetic independent issuer; only public CA and leaves reach fixture."""
    ca_key = directory / 'ca.key'
    ca_cert = directory / 'ca.crt'
    checked(
        [
            'openssl',
            'req',
            '-x509',
            '-newkey',
            'rsa:2048',
            '-nodes',
            '-keyout',
            str(ca_key),
            '-out',
            str(ca_cert),
            '-days',
            '1',
            '-subj',
            '/CN=KAORI disposable issuer',
            '-addext',
            'basicConstraints=critical,CA:TRUE',
            '-addext',
            'keyUsage=critical,keyCertSign,cRLSign',
        ],
        'SYNTHETIC_CA',
    )
    for name in ('server', 'reader', 'wrong', 'replacement', 'registration-old', 'registration-new'):
        key = directory / f'{name}.key'
        csr = directory / f'{name}.csr'
        cert = directory / f'{name}.crt'
        extensions = directory / f'{name}.ext'
        usage = 'serverAuth' if name == 'server' else 'clientAuth'
        extensions.write_text(
            'basicConstraints=critical,CA:FALSE\n'
            'keyUsage=critical,digitalSignature,keyEncipherment\n'
            f'extendedKeyUsage={usage}\n' + ('subjectAltName=IP:127.0.0.1\n' if name == 'server' else ''),
            encoding='ascii',
        )
        checked(
            [
                'openssl',
                'req',
                '-new',
                '-newkey',
                'rsa:2048',
                '-nodes',
                '-keyout',
                str(key),
                '-out',
                str(csr),
                '-subj',
                f'/CN=fixture-{name}',
            ],
            'SYNTHETIC_LEAF',
        )
        checked(
            [
                'openssl',
                'x509',
                '-req',
                '-in',
                str(csr),
                '-CA',
                str(ca_cert),
                '-CAkey',
                str(ca_key),
                '-CAcreateserial',
                '-out',
                str(cert),
                '-days',
                '1',
                '-extfile',
                str(extensions),
            ],
            'SYNTHETIC_SIGN',
        )
        purpose = 'sslserver' if name == 'server' else 'sslclient'
        checked(['openssl', 'verify', '-purpose', purpose, '-CAfile', str(ca_cert), str(cert)], 'SYNTHETIC_VERIFY')


def qualified_container(row: dict) -> bool:
    host = row['HostConfig']
    return (
        host['NetworkMode'] == 'none'
        and not host['Privileged']
        and host['ReadonlyRootfs']
        and not host.get('PortBindings')
        and all(mount['Type'] != 'bind' for mount in row['Mounts'])
    )


def token_contract_failures(data: dict, *, auto_auth: bool = False, proxy_view: bool = False) -> tuple[str, ...]:
    """Check exact issuance and absolute lifetime separately from remaining TTL."""
    ttl = data.get('ttl')
    # Native Auto-Auth may already have renewed before the first proxy lookup.
    # Renewal can request the provider's default TTL, bounded by the explicit cap.
    limit = MAX_TTL if auto_auth else TTL
    checks = (
        ('POLICIES', data.get('policies') == ['fixture-reader']),
        ('RENEWABLE', data.get('renewable') is True),
        ('TOKEN_TYPE', data.get('type') == 'service'),
        ('CREATION_TTL', type(data.get('creation_ttl')) is int and data['creation_ttl'] == TTL),
        ('EXPLICIT_MAX_TTL', type(data.get('explicit_max_ttl')) is int and data['explicit_max_ttl'] == MAX_TTL),
        ('REMAINING_TTL', type(ttl) is int and 0 < ttl <= limit),
        ('ACCESSOR', proxy_view or (isinstance(data.get('accessor'), str) and bool(data['accessor']))),
    )
    return tuple(name for name, passed in checks if not passed)


def token_contract(data: dict, *, auto_auth: bool = False, proxy_view: bool = False) -> bool:
    return not token_contract_failures(data, auto_auth=auto_auth, proxy_view=proxy_view)


def require_token_contract(data: dict, stage: str, *, auto_auth: bool = False, proxy_view: bool = False) -> None:
    failures = token_contract_failures(data, auto_auth=auto_auth, proxy_view=proxy_view)
    if failures:
        # Fixed field names only; no policy values, accessors, token IDs or response bodies.
        print('TOKEN_CONTRACT_DIAGNOSTIC=' + ','.join(failures), flush=True)
    require(not failures, stage)


def accessor_set(response) -> set[str]:
    """Accept CLI list JSON or the equivalent API envelope; never print identifiers."""
    if isinstance(response, dict):
        response = response.get('data', {}).get('keys')
    require(isinstance(response, list), 'OPERATOR_ACCESSOR_LIST')
    require(all(isinstance(value, str) and bool(value) for value in response), 'OPERATOR_ACCESSOR_LIST')
    require(len(response) == len(set(response)), 'OPERATOR_ACCESSOR_LIST')
    return set(response)


def observed_accessor(baseline: set[str], current: set[str]) -> str | None:
    """Only a unique new token on the otherwise isolated fixture is admissible."""
    require(baseline <= current, 'OPERATOR_ACCESSOR_BASELINE')
    new = current - baseline
    require(len(new) <= 1, 'OPERATOR_ACCESSOR_AMBIGUOUS')
    return next(iter(new), None)


def proxy_accessor_matches(data: dict, accessor: str) -> bool:
    """A hidden accessor is allowed only with independent operator evidence."""
    visible = data.get('accessor')
    return visible is None or visible == '' or visible == accessor


def interrupted_replacement_denied(returncode: int, stderr: bytes) -> bool:
    """Require an HTTP failure, not an unrelated CLI or transport error."""
    return returncode != 0 and re.search(rb'Code:\s*(400|403|500|503)\b', stderr) is not None


def retired_credential_denied(returncode: int, stderr: bytes, *, kind: str) -> bool:
    """A provider rejection, never a transport outage or generic CLI failure."""
    if returncode == 0:
        return False
    statuses = set(re.findall(rb'Code:\s*([45][0-9][0-9])\b', stderr))
    if kind == 'certificate':
        # Exact OpenBao 2.7.3 certificate-auth rejection classes.
        return statuses == {b'400'} and any(
            message in stderr.lower()
            for message in (
                b'invalid certificate or no client certificate supplied',
                b'no chain matching all constraints could be found for this login certificate',
            )
        )
    if kind == 'token':
        return statuses == {b'403'}
    if kind == 'accessor':
        return statuses == {b'400'} and b'invalid accessor' in stderr.lower()
    return False


def within_previous_token_lifetime(ttl: object, elapsed: float) -> bool:
    """Leave a conservative five-second margin before natural expiry."""
    return type(ttl) is int and 15 < ttl <= 300 and 0 <= elapsed < ttl - 5


def diagnostic_codes(raw: bytes) -> tuple[str, ...]:
    """Only fixed classifications; never forward provider logs or response data."""
    lower = raw.lower()
    categories = (
        (
            'CONFIG',
            (b'error parsing', b'error loading config', b'error validating configuration', b'unknown configuration'),
        ),
        ('TLS', (b'x509:', b'tls handshake', b'certificate signed by unknown', b'certificate verify')),
        ('AUTH', (b'error authenticating', b'authentication failed', b'failed to authenticate')),
        ('PERMISSION', (b'permission denied', b'operation not permitted')),
        ('CONNECTION', (b'connection refused', b'connection reset', b'no such host')),
        ('TOKEN', (b'invalid token', b'no token', b'token not found')),
    )
    codes = [name for name, patterns in categories if any(pattern in lower for pattern in patterns)]
    for status in sorted(set(re.findall(rb'code:\s*([45][0-9][0-9])\b', lower))):
        codes.append('HTTP_' + status.decode('ascii'))
    return tuple(codes) or ('UNCLASSIFIED',)


def main() -> int:
    cid = None
    stage = 'LOCAL_DOCKER'
    last_error = b''
    proxy_started = False
    try:
        require(not os.getenv('DOCKER_HOST') and not os.getenv('DOCKER_TLS_VERIFY'), stage)
        endpoint = checked(['docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'], stage)
        require(endpoint.strip().startswith(b'unix:///'), stage)
        stage = 'LOCAL_PINNED_IMAGE'
        checked(['docker', 'image', 'inspect', IMAGE], stage)
        stage = 'DISPOSABLE_CONTAINER'
        launch = checked(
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
                'while :; do sleep 60; done',
            ],
            stage,
        )
        candidate = launch.decode('ascii').strip()
        require(re.fullmatch(r'[a-f0-9]{64}', candidate) is not None, stage)
        cid = candidate
        row = json.loads(checked(['docker', 'inspect', '--type', 'container', cid], stage))[0]
        require(qualified_container(row), stage)
        require(checked(['docker', 'exec', cid, 'id', '-u'], stage).strip() != b'0', stage)
        checked(['docker', 'exec', cid, '/bin/sh', '-ec', f'umask 077; mkdir {PRIVATE}'], stage)

        def put(name, value):
            checked(
                [
                    'docker',
                    'exec',
                    '-i',
                    cid,
                    '/bin/sh',
                    '-ec',
                    'umask 077; cat > "$1"',
                    'fixture',
                    f'{PRIVATE}/{name}',
                ],
                stage,
                value,
            )

        def bao(args, token='', payload=b'', *, proxy=False, certificate=''):
            # Synthetic token and payload only over stdin; no persistent token helper.
            address = PROXY if proxy else DIRECT
            command = (
                'IFS= read -r BAO_TOKEN; export BAO_TOKEN; export BAO_ADDR="$1"; shift; '
                'unset VAULT_TOKEN VAULT_ADDR BAO_NAMESPACE VAULT_NAMESPACE BAO_CLIENT_CERT BAO_CLIENT_KEY; '
                f'export BAO_CACERT={PRIVATE}/ca.crt; export BAO_MAX_RETRIES=0; '
            )
            if certificate:
                require(
                    certificate in ('reader', 'wrong', 'replacement', 'registration-old', 'registration-new')
                    and not proxy,
                    stage,
                )
                command += (
                    f'export BAO_CLIENT_CERT={PRIVATE}/{certificate}.crt BAO_CLIENT_KEY={PRIVATE}/{certificate}.key; '
                )
            return run(
                ['docker', 'exec', '-i', cid, '/bin/sh', '-ec', command + 'exec bao "$@"', 'fixture', address, *args],
                token.encode('ascii') + b'\n' + payload,
            )

        def command(args, token='', payload=b'', *, proxy=False, expect_json=False):
            nonlocal last_error
            result = bao(args, token, payload, proxy=proxy)
            last_error = result.stderr
            require(result.returncode == 0, stage)
            return json.loads(result.stdout) if expect_json else None

        def write(path, values, token='', *, expect_json=False):
            return command(
                ['write', '-format=json', path, '-'], token, json.dumps(values).encode('ascii'), expect_json=expect_json
            )

        def denied(result):
            nonlocal last_error
            last_error = result.stderr
            require(result.returncode != 0 and re.search(rb'Code:\s*(400|403)\b', result.stderr) is not None, stage)

        stage = 'SYNTHETIC_CERTIFICATES'
        with tempfile.TemporaryDirectory(prefix='kaori-proxy-fixture-') as temp:
            directory = Path(temp)
            generate_certificates(directory)
            for name in (
                'ca.crt',
                'server.crt',
                'server.key',
                'reader.crt',
                'reader.key',
                'wrong.crt',
                'wrong.key',
                'replacement.crt',
                'replacement.key',
                'registration-old.crt',
                'registration-old.key',
                'registration-new.crt',
                'registration-new.key',
            ):
                put(name, (directory / name).read_bytes())
            # Only disposable synthetic certificates/keys are delivered to tmpfs.
            proof_leaves = {
                name: (directory / f'{name}.crt').read_text(encoding='ascii')
                for name in ('reader', 'replacement', 'registration-old', 'registration-new')
            }
            reader_cert = (directory / 'reader.crt').read_text(encoding='ascii')
            replacement_cert = (directory / 'replacement.crt').read_bytes()
            replacement_key = (directory / 'replacement.key').read_bytes()
            put('active.crt', (directory / 'reader.crt').read_bytes())
            put('active.key', (directory / 'reader.key').read_bytes())
        put('server.hcl', SERVER_CONFIG.encode('ascii'))
        put('proxy.hcl', PROXY_CONFIG.encode('ascii'))
        stage = 'PINNED_TLS_PROVIDER'
        checked(
            [
                'docker',
                'exec',
                '-d',
                cid,
                '/bin/sh',
                '-ec',
                f'exec bao server -config={PRIVATE}/server.hcl >{PRIVATE}/server.log 2>&1',
            ],
            stage,
        )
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

        def enroll_reader(certificate_pem):
            write(
                'auth/fixture-cert/certs/reader',
                {
                    'certificate': certificate_pem,
                    'token_policies': ['fixture-reader'],
                    'token_no_default_policy': True,
                    'token_type': 'service',
                    'token_ttl': TTL,
                    'token_max_ttl': MAX_TTL,
                    'token_explicit_max_ttl': MAX_TTL,
                },
                root,
            )

        enroll_reader(reader_cert)
        denied(
            bao(
                ['write', '-format=json', 'auth/fixture-cert/login', '-'],
                payload=b'{"name":"reader"}',
                certificate='wrong',
            )
        )
        print('WRONG_CERTIFICATE_DENIED=PASS', flush=True)
        stage = 'DIRECT_CERTIFICATE_LOGIN'
        login = bao(
            ['write', '-format=json', 'auth/fixture-cert/login', '-'],
            payload=b'{"name":"reader"}',
            certificate='reader',
        )
        last_error = login.stderr
        require(login.returncode == 0, stage)
        auth = json.loads(login.stdout)['auth']
        direct = command(['read', '-format=json', 'auth/token/lookup-self'], auth['client_token'], expect_json=True)[
            'data'
        ]
        require_token_contract(direct, stage)
        control_accessor = direct['accessor']
        write('auth/token/revoke-accessor', {'accessor': control_accessor}, root)
        del login, auth, direct
        print('DIRECT_CERTIFICATE_LOGIN=PASS', flush=True)

        def operator_accessors():
            # Existing synthetic bootstrap root is used only against DIRECT.
            return accessor_set(command(['list', '-format=json', 'auth/token/accessors'], root, expect_json=True))

        stage = 'OPERATOR_ACCESSOR_BASELINE'
        baseline = operator_accessors()
        require(len(baseline) == 1 and control_accessor not in baseline, stage)
        print('OPERATOR_ACCESSOR_BASELINE=PASS', flush=True)
        stage = 'PROXY_STARTUP'
        checked(
            [
                'docker',
                'exec',
                '-d',
                cid,
                '/bin/sh',
                '-ec',
                f'umask 077; set +e; env -i PATH="$PATH" HOME={PRIVATE} '
                f'bao proxy -config={PRIVATE}/proxy.hcl >{PRIVATE}/proxy.log 2>&1; '
                f'printf "%s\\n" "$?" >{PRIVATE}/proxy.exit',
            ],
            stage,
        )
        proxy_started = True

        def lookup(previous=None):
            nonlocal last_error
            deadline = time.monotonic() + 60
            while True:
                result = bao(['read', '-format=json', 'auth/token/lookup-self'], proxy=True)
                last_error = result.stderr
                if result.returncode == 0:
                    data = json.loads(result.stdout)['data']
                    require_token_contract(data, stage + '_TOKEN_CONTRACT', auto_auth=True, proxy_view=True)
                    candidate_accessor = observed_accessor(baseline, operator_accessors())
                    if candidate_accessor is not None and candidate_accessor != previous:
                        evidence = write(
                            'auth/token/lookup-accessor', {'accessor': candidate_accessor}, root, expect_json=True
                        )['data']
                        require_token_contract(evidence, stage + '_OPERATOR_TOKEN_CONTRACT', auto_auth=True)
                        require(
                            evidence['accessor'] == candidate_accessor
                            and proxy_accessor_matches(data, candidate_accessor),
                            'OPERATOR_ACCESSOR_MISMATCH',
                        )
                        return candidate_accessor
                exited = run(['docker', 'exec', cid, 'test', '-f', f'{PRIVATE}/proxy.exit'])
                require(exited.returncode != 0, 'PROXY_PROCESS_EXITED')
                require(time.monotonic() < deadline, stage)
                time.sleep(1)

        stage = 'PROXY_TOKEN_LOOKUP'
        accessor = lookup()
        print('PROXY_TOKEN_LOOKUP=PASS', flush=True)
        print('OPERATOR_ACCESSOR_CORRELATION=PASS', flush=True)
        stage = 'PROXY_SCOPED_READ'
        data = command(['read', '-format=json', 'fixture/data/allowed'], proxy=True, expect_json=True)
        require(data['data']['data'] == {'value': 'synthetic-allowed'}, stage)
        stage = 'PROXY_FORCED_TOKEN_DENIAL'
        # Even supplying the synthetic root token cannot override the proxy's role.
        denied(bao(['read', '-format=json', 'fixture/data/denied'], root, proxy=True))
        denied(bao(['read', '-format=json', 'sys/auth'], root, proxy=True))
        denied(bao(['list', '-format=json', 'auth/token/accessors'], root, proxy=True))
        print('SCOPED_FORCED_AUTO_AUTH=PASS', flush=True)
        stage = 'NATIVE_RENEWAL'
        time.sleep(TTL + 5)
        require(lookup() == accessor, stage)
        print('NATIVE_TOKEN_RENEWAL=PASS', flush=True)
        stage = 'NATIVE_REAUTHENTICATION'
        write('auth/token/revoke-accessor', {'accessor': accessor}, root)
        denied(
            bao(
                ['write', '-format=json', 'auth/token/lookup-accessor', '-'],
                root,
                json.dumps({'accessor': accessor}).encode('ascii'),
            )
        )
        renewed_accessor = lookup(previous=accessor)
        require(renewed_accessor != accessor, stage)
        data = command(['read', '-format=json', 'fixture/data/allowed'], proxy=True, expect_json=True)
        require(data['data']['data'] == {'value': 'synthetic-allowed'}, stage)
        print('NATIVE_TOKEN_REAUTHENTICATION=PASS', flush=True)

        # The replacement leaf was issued outside the provider container.
        # Explicitly retire old trust and token before delivering the new pair.
        # This proves a fail-closed, interrupted replacement, not zero downtime.
        stage = 'CERTIFICATE_RETIREMENT'
        enroll_reader(replacement_cert.decode('ascii'))
        denied(
            bao(
                ['write', '-format=json', 'auth/fixture-cert/login', '-'],
                payload=b'{"name":"reader"}',
                certificate='reader',
            )
        )
        write('auth/token/revoke-accessor', {'accessor': renewed_accessor}, root)
        denied(
            bao(
                ['write', '-format=json', 'auth/token/lookup-accessor', '-'],
                root,
                json.dumps({'accessor': renewed_accessor}).encode('ascii'),
            )
        )
        require(operator_accessors() == baseline, stage)
        print('CERTIFICATE_RETIREMENT=PASS', flush=True)

        stage = 'CERTIFICATE_REPLACEMENT_FAIL_CLOSED'
        result = bao(['read', '-format=json', 'fixture/data/allowed'], proxy=True)
        last_error = result.stderr
        require(interrupted_replacement_denied(result.returncode, result.stderr), stage)
        require(operator_accessors() == baseline, stage)
        exited = run(['docker', 'exec', cid, 'test', '-f', f'{PRIVATE}/proxy.exit'])
        require(exited.returncode != 0, stage)
        print('CERTIFICATE_REPLACEMENT_FAIL_CLOSED=PASS', flush=True)

        stage = 'CERTIFICATE_REPLACEMENT_DELIVERY'
        put('active.crt', replacement_cert)
        put('active.key', replacement_key)
        del replacement_key, replacement_cert
        stage = 'CERTIFICATE_REPLACEMENT_REAUTHENTICATION'
        replacement_accessor = lookup(previous=renewed_accessor)
        require(replacement_accessor not in {accessor, renewed_accessor}, stage)
        data = command(['read', '-format=json', 'fixture/data/allowed'], proxy=True, expect_json=True)
        require(data['data']['data'] == {'value': 'synthetic-allowed'}, stage)
        denied(
            bao(
                ['write', '-format=json', 'auth/fixture-cert/login', '-'],
                payload=b'{"name":"reader"}',
                certificate='reader',
            )
        )
        denied(bao(['read', '-format=json', 'fixture/data/denied'], root, proxy=True))
        denied(bao(['list', '-format=json', 'auth/token/accessors'], root, proxy=True))
        print('CERTIFICATE_REPLACEMENT_REAUTHENTICATION=PASS', flush=True)

        # Exercise the same two exact native auth mount prefixes used by
        # independent restore, using only disposable synthetic identities.
        # Preserve old bearer tokens only in this process, never a file/argv.
        stage = 'RECOVERY_NEGATIVE_CREDENTIAL_PROOF'
        roles = (
            ('kaori-checkpoint-cert', 'checkpoint', 'reader', 'replacement'),
            ('kaori-registration-cert', 'registration', 'registration-old', 'registration-new'),
        )

        def proof_enroll(mount, role, certificate):
            write(
                f'auth/{mount}/certs/{role}',
                {
                    'certificate': proof_leaves[certificate],
                    'token_policies': ['fixture-reader'],
                    'token_no_default_policy': True,
                    'token_type': 'service',
                    'token_ttl': 300,
                    'token_max_ttl': 900,
                    'token_explicit_max_ttl': 900,
                    'token_period': 0,
                    'token_num_uses': 0,
                },
                root,
            )

        def proof_login(mount, role, certificate):
            nonlocal last_error
            result = bao(
                ['write', '-format=json', f'auth/{mount}/login', '-'],
                payload=json.dumps({'name': role}).encode('ascii'),
                certificate=certificate,
            )
            last_error = result.stderr
            require(result.returncode == 0, stage)
            issued = json.loads(result.stdout)['auth']
            token = issued['client_token']
            observed = command(['read', '-format=json', 'auth/token/lookup-self'], token, expect_json=True)['data']
            require(
                observed.get('path') == f'auth/{mount}/login'
                and observed.get('policies') == ['fixture-reader']
                and observed.get('type') == 'service'
                and observed.get('renewable') is True
                and observed.get('creation_ttl') == 300
                and observed.get('explicit_max_ttl') == 900
                and type(observed.get('ttl')) is int
                and 0 < observed['ttl'] <= 300
                and isinstance(issued.get('accessor'), str)
                and bool(issued['accessor'])
                and observed.get('accessor') == issued['accessor'],
                stage,
            )
            return token, issued['accessor']

        def proof_denied(result, *, kind):
            nonlocal last_error
            last_error = result.stderr
            require(retired_credential_denied(result.returncode, result.stderr, kind=kind), stage)

        old = []
        fresh = []
        for mount, role, original, _ in roles:
            command(['auth', 'enable', f'-path={mount}', 'cert'], root)
            proof_enroll(mount, role, original)
            old.append(proof_login(mount, role, original))
        require(len({accessor for _, accessor in old}) == 2, stage)
        for index, (mount, role, original, replacement) in enumerate(roles):
            stage = 'RECOVERY_' + role.upper() + '_NEGATIVE_PROOF'
            previous_token, previous_accessor = old[index]
            # Establish positive control immediately before mutation; a
            # previously expired token cannot count as a revocation proof.
            observed_at = time.monotonic()
            previous = command(['read', '-format=json', 'auth/token/lookup-self'], previous_token, expect_json=True)[
                'data'
            ]
            require(
                previous.get('accessor') == previous_accessor
                and previous.get('path') == f'auth/{mount}/login'
                and within_previous_token_lifetime(previous.get('ttl'), 0),
                stage,
            )
            previous_ttl = previous['ttl']
            del previous
            proof_enroll(mount, role, replacement)
            proof_denied(
                bao(
                    ['write', '-format=json', f'auth/{mount}/login', '-'],
                    payload=json.dumps({'name': role}).encode('ascii'),
                    certificate=original,
                ),
                kind='certificate',
            )
            write(f'sys/leases/revoke-prefix/auth/{mount}/', {'sync': True}, root)
            proof_denied(bao(['read', '-format=json', 'auth/token/lookup-self'], previous_token), kind='token')
            require(within_previous_token_lifetime(previous_ttl, time.monotonic() - observed_at), stage)
            proof_denied(
                bao(
                    ['write', '-format=json', 'auth/token/lookup-accessor', '-'],
                    root,
                    json.dumps({'accessor': previous_accessor}).encode('ascii'),
                ),
                kind='accessor',
            )
            require(previous_accessor not in operator_accessors(), stage)
            # A token from the other exact mount must survive this scoped
            # operation (old registration on the first pass; new checkpoint on the second).
            other_token, other_accessor = old[1] if index == 0 else fresh[0]
            other_mount = roles[1 - index][0]
            control = command(['read', '-format=json', 'auth/token/lookup-self'], other_token, expect_json=True)['data']
            require(
                control.get('accessor') == other_accessor and control.get('path') == f'auth/{other_mount}/login', stage
            )
            fresh.append(proof_login(mount, role, replacement))
            require(len({accessor for _, accessor in old + fresh}) == len(old + fresh), stage)
            proof_denied(
                bao(
                    ['write', '-format=json', f'auth/{mount}/login', '-'],
                    payload=json.dumps({'name': role}).encode('ascii'),
                    certificate=original,
                ),
                kind='certificate',
            )
            print(stage + '=PASS', flush=True)
        # No raw bearer token/accessor/certificate or private key is emitted.
        # Keep final positive controls and exact retirement in the same process.
        for index, (mount, role, _, _) in enumerate(roles):
            stage = 'RECOVERY_FINAL_' + role.upper() + '_PROOF'
            command(['read', '-format=json', 'auth/token/lookup-self'], fresh[index][0], expect_json=True)
            proof_denied(bao(['read', '-format=json', 'auth/token/lookup-self'], old[index][0]), kind='token')
            write(f'sys/leases/revoke-prefix/auth/{mount}/', {'sync': True}, root)
            proof_denied(bao(['read', '-format=json', 'auth/token/lookup-self'], fresh[index][0]), kind='token')
        del old, fresh, previous_token, previous_accessor, other_token, other_accessor
        stage = 'CLEANUP'
        checked(['docker', 'rm', '-f', cid], stage)
        cid = None
        print('DISPOSABLE_RECOVERY_NEGATIVE_PROOF=PASS 2/2', flush=True)
        print('DISPOSABLE_PROXY_QUALIFICATION=PASS', flush=True)
        return 0
    except Exception as exc:
        if proxy_started and cid is not None:
            try:
                logs = run(['docker', 'exec', cid, 'cat', f'{PRIVATE}/proxy.log'])
                last_error += b'\n' + logs.stdout
            except Exception:
                pass
        detail = str(exc) if isinstance(exc, ValueError) else ''
        if detail in {
            'PROXY_PROCESS_EXITED',
            stage + '_TOKEN_CONTRACT',
            stage + '_OPERATOR_TOKEN_CONTRACT',
            'OPERATOR_ACCESSOR_LIST',
            'OPERATOR_ACCESSOR_BASELINE',
            'OPERATOR_ACCESSOR_AMBIGUOUS',
            'OPERATOR_ACCESSOR_MISMATCH',
        }:
            stage = detail
        print('PROXY_DIAGNOSTIC=' + ','.join(diagnostic_codes(last_error)), flush=True)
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
