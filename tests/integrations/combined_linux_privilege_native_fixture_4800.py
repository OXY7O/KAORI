"""Actual selected privilege read endpoints in three isolated fixture containers.

The machine IDs, owner approval and target placement are test-only, never
live VM source authority. Each endpoint performs the real native UID and
sudo policy-list read against its existing immutable workspace image. No
sudo command, new sudo rule, target SSH, worker or execution is admitted.
"""

from __future__ import annotations

import ipaddress
import json
import secrets
import selectors
import subprocess
import tempfile
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from scripts.devcontainer import combined_linux_native_sources as native
from scripts.devcontainer import combined_linux_read_transport as transport

LABEL = 'org.kaori.fixture.native-privilege-cohort'
IMAGE = 'kaori-dev-fresh-vscode-647d23ca3d9118a3-workspace:latest'
FIXTURE = '/tmp/kaori-privilege-fixture'
WORKSPACE = '/workspace/kaori'


def require(value):
    if not value:
        raise ValueError('Disposable privilege cohort refused')


def docker(*args, payload=None):
    result = subprocess.run(['docker', *args], input=payload, capture_output=True, check=False, timeout=45)
    if result.returncode:
        import re

        raw = result.stderr.decode('utf-8', 'replace')
        kinds = [
            kind
            for kind in (
                'SyntaxError',
                'AssertionError',
                'SourceRefused',
                'FileNotFoundError',
                'PermissionError',
                'ReadRefused',
                'ValueError',
            )
            if re.search(r'\b' + kind + r'\b', raw)
        ]
        print('DISPOSABLE_PRIVILEGE_REFUSED=' + args[0] + '; ' + ','.join(kinds), flush=True)
    require(result.returncode == 0)
    return result.stdout


def run_child(cid, code, payload=None):
    compile(code, 'fixture-child', 'exec')
    return docker('exec', '-i', cid, 'python', '-B', '-c', code, payload=payload)


def name(value):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, value)])


def certificate(key, label, *, issuer=None, signer=None, ip=None):
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name(label))
        .issuer_name(issuer.subject if issuer else name(label))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True)
    )
    if issuer is not None:
        builder = builder.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]),
            critical=False,
        )
        if ip is not None:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]), critical=False
            )
    return builder.sign(signer or key, hashes.SHA256())


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM)


def private(key):
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def pin(cert):
    raw = cert.public_bytes(serialization.Encoding.DER)
    return sha256(raw).hexdigest(), transport.spki_pin(raw)


def main():
    checkout = Path.cwd().resolve()
    nonce = secrets.token_hex(8)
    network = 'kaori-privilege-' + nonce
    network_id = docker('network', 'create', '--internal', '--label', LABEL + '=' + nonce, network).decode().strip()
    containers = []
    try:
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca = certificate(ca_key, 'fixture-ca')
        client_key = ec.generate_private_key(ec.SECP256R1())
        client_cert = certificate(client_key, 'fixture-reader', issuer=ca, signer=ca_key)
        owner = ed25519.Ed25519PrivateKey.generate()
        owner_pin = owner.public_key().public_bytes_raw().hex()
        scope = sha256(('fixture-privilege:' + nonce).encode()).hexdigest()
        endpoints = []
        for index in range(3):
            cid = (
                docker(
                    'run',
                    '-d',
                    '--rm',
                    '--pull',
                    'never',
                    '--name',
                    network + '-' + str(index),
                    '--network',
                    network,
                    '--label',
                    LABEL + '=' + nonce,
                    '--user',
                    '0:0',
                    '--cap-drop',
                    'ALL',
                    '--cap-add',
                    'SETUID',
                    '--cap-add',
                    'SETGID',
                    '--security-opt',
                    'no-new-privileges:true',
                    '--log-driver',
                    'none',
                    '--mount',
                    f'type=bind,source={checkout},target={WORKSPACE},readonly',
                    '--workdir',
                    WORKSPACE,
                    '--entrypoint',
                    'sh',
                    IMAGE,
                    '-ec',
                    'sleep 600',
                )
                .decode()
                .strip()
            )
            containers.append(cid)
            ip = (
                docker('inspect', '--format', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', cid)
                .decode()
                .strip()
            )
            binding_raw = run_child(
                cid,
                """
import json,os,pwd,sys
from dataclasses import asdict
from pathlib import Path
from scripts.devcontainer import combined_linux_native_sources as n
data=json.load(sys.stdin); root=Path('/tmp/kaori-privilege-fixture'); root.mkdir(mode=0o700)
for item in ('config','claims'): (root/item).mkdir(mode=0o700)
p=Path('/etc/machine-id')
assert not p.is_symlink()
p.write_text(data['machine']+chr(10)); p.chmod(0o644)
account=pwd.getpwnam('vscode')
assert account.pw_uid==1000 and os.getuid()==os.geteuid()==0
binding=n.LocalSourceBinding('privileged_identity',data['asset'],n._machine_fingerprint(),n._implementation_fingerprint(),principal=account.pw_name,uid=account.pw_uid)
first=n.observe_privilege_policy(binding,binding.principal,binding.uid)
assert first.state=='eligible'
print(json.dumps(asdict(binding),sort_keys=True,separators=(',',':')))
""",
                transport._canonical({'asset': f'fixture-{index}', 'machine': secrets.token_hex(16)}),
            )
            binding = native.LocalSourceBinding(**json.loads(binding_raw))
            cert_key = ec.generate_private_key(ec.SECP256R1())
            cert = certificate(cert_key, f'fixture-target-{index}', issuer=ca, signer=ca_key, ip=ip)
            client_pin, client_spki = pin(client_cert)
            server_pin, server_spki = pin(cert)
            admit = transport.ReadAdmission(
                scope,
                binding,
                client_pin,
                server_pin,
                client_spki,
                server_spki,
                int(time.time() * 1000) + 180000,
                policy_reader_uid=0,
            )
            endpoints.append((cid, ip, admit, cert, cert_key))
        require(len({a.binding.machine_fingerprint for _, _, a, _, _ in endpoints}) == 3)
        require(len({a.server_spki for _, _, a, _, _ in endpoints}) == 3)
        source_ref = sha256(
            transport._canonical(
                {
                    'schema': 'kaori.linux-native-provider-source.v1',
                    'purpose': 'privileged_identity',
                    'assets': [a.binding.asset_id for _, _, a, _, _ in endpoints],
                    'native_identities': {a.binding.asset_id: asdict(a.binding) for _, _, a, _, _ in endpoints},
                }
            )
        ).hexdigest()
        manifest = sha256(
            transport._canonical(
                {
                    'scope': scope,
                    'endpoints': {
                        a.binding.asset_id: {'admission': asdict(a), 'address': [ip, 17443]}
                        for _, ip, a, _, _ in endpoints
                    },
                }
            )
        ).hexdigest()
        installation = sha256(('fixture-installation:' + nonce).encode()).hexdigest()
        with tempfile.TemporaryDirectory(prefix='kaori-privilege-client-') as tmp:
            root = Path(tmp)
            ca_path, client_path, key_path = root / 'ca.crt', root / 'client.crt', root / 'client.key'
            for file, data in ((ca_path, pem(ca)), (client_path, pem(client_cert)), (key_path, private(client_key))):
                file.write_bytes(data)
                file.chmod(0o600)
            for cid, ip, admit, cert, cert_key in endpoints:
                raw = run_child(
                    cid,
                    """
import json,sys
from pathlib import Path
from scripts.devcontainer import combined_linux_endpoint_launcher as l
p=json.load(sys.stdin); root=Path('/tmp/kaori-privilege-fixture'); config=root/'config'
for name,value in p['tls'].items():
    target=config/name; target.write_text(value); target.chmod(0o600)
admit=l._admission(p['admission'])
payload=l.deployment_payload(
    admit,tuple(p['address']),p['ca_pin'],config,root/'claims',read_count=1,
    installation_fingerprint=p['installation'],
    provider_source_fingerprint=p['source'],transport_manifest_fingerprint=p['manifest'])
print(json.dumps(payload,sort_keys=True,separators=(',',':')))
""",
                    transport._canonical(
                        {
                            'admission': asdict(admit),
                            'address': [ip, 17443],
                            'ca_pin': pin(ca)[0],
                            'installation': installation,
                            'source': source_ref,
                            'manifest': manifest,
                            'tls': {
                                'ca.crt': pem(ca).decode(),
                                'server.crt': pem(cert).decode(),
                                'server.key': private(cert_key).decode(),
                            },
                        }
                    ),
                )
                payload = json.loads(raw)
                require(transport._canonical(payload['admission']) == transport._canonical(asdict(admit)))
                require(payload['address'] == [ip, 17443] and payload['installation_fingerprint'] == installation)
                require(
                    payload['provider_source_fingerprint'] == source_ref
                    and payload['transport_manifest_fingerprint'] == manifest
                )
                require(payload['execution_authorized'] is payload['mutation_authorized'] is False)
                wire = transport._canonical(
                    {'payload': payload, 'signature': owner.sign(transport._canonical(payload)).hex()}
                )
                digest = sha256(wire).hexdigest()
                run_child(
                    cid,
                    "from pathlib import Path\nimport sys\np=Path('/tmp/kaori-privilege-fixture/config/deployment.json');p.write_bytes(sys.stdin.buffer.read());p.chmod(0o600)",
                    wire,
                )
                proc = subprocess.Popen(
                    [
                        'docker',
                        'exec',
                        cid,
                        'python',
                        '-B',
                        '-m',
                        'scripts.devcontainer.combined_linux_endpoint_launcher',
                        '--config-dir',
                        FIXTURE + '/config',
                        '--claims-dir',
                        FIXTURE + '/claims',
                        '--owner-pin',
                        owner_pin,
                        '--deployment-sha256',
                        digest,
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    with selectors.DefaultSelector() as sel:
                        sel.register(proc.stdout, selectors.EVENT_READ)
                        require(bool(sel.select(15)))
                    require(proc.stdout.readline().strip() == b'NATIVE_READ_ENDPOINT=READY')
                    result = transport.ReadClient(admit, ca_path, client_path, key_path, (ip, 17443)).privilege()
                    require(result.state == 'eligible' and result.binding == admit.binding)
                    require(proc.wait(timeout=20) == 0)
                    require(proc.stdout.readline().strip() == b'NATIVE_READ_ENDPOINT=COMPLETE; reads=1; authority=none')
                    claims = run_child(
                        cid,
                        "from pathlib import Path\np=Path('/tmp/kaori-privilege-fixture/claims'); print(len(list(p.glob('*.claim'))),len(list(p.glob('*.launch'))))",
                    )
                    require(claims.strip() == b'1 1')
                    print('DISPOSABLE_SELECTED_PRIVILEGE=' + admit.binding.asset_id + '; PASS', flush=True)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait(timeout=10)
                    proc.stdout.close()
        print(
            'DISPOSABLE_PRIVILEGE_COHORT=PASS; 3 actual native read-only sudo policies over owner-signed distinct mTLS fixture endpoints; no root command executed',
            flush=True,
        )
    finally:
        for cid in containers:
            actual = docker('inspect', '--format', '{{index .Config.Labels "' + LABEL + '"}}', cid).decode().strip()
            require(actual == nonce)
            docker('rm', '-f', cid)
        actual = (
            docker('network', 'inspect', '--format', '{{index .Labels "' + LABEL + '"}}', network_id).decode().strip()
        )
        require(actual == nonce)
        docker('network', 'rm', network_id)
        print('DISPOSABLE_PRIVILEGE_FIXTURE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    main()
