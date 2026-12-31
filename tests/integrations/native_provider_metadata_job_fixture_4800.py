"""Actual isolated TLS OpenBao metadata-only JWT workload, no existing authority."""

from __future__ import annotations

import base64
import json
import secrets
import subprocess
import tempfile
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.integrations.combined_native_openbao_fixture_4800 import DisposableNativeProvider
from tests.integrations.combined_prepared_roles_native_4800 import docker, require

ROOT = Path(__file__).resolve().parents[2]
PURPOSE = 'independent_clock_reference'
IMAGE = 'kaori-dev-fresh-vscode-647d23ca3d9118a3-workspace:latest'
LABEL = 'org.kaori.fixture.metadata-reader'


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def main():
    nonce = secrets.token_hex(8)
    project = 'kaori-dev-fresh-vscode-' + nonce
    network = project + '_default'
    require(network not in docker('network', 'ls', '--format', '{{.Name}}').splitlines())
    ident = docker('network', 'create', '--label', LABEL + '=' + nonce, network)
    provider = DisposableNativeProvider(project, network)
    tool = docker('image', 'inspect', '--format', '{{.Id}}', IMAGE)
    try:
        provider.start()
        with tempfile.TemporaryDirectory(prefix='kaori-native-provider-meta-fixture-') as folder:
            directory = Path(folder)
            key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
            pem = key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
            credential = directory / 'identity.pem'
            credential.write_bytes(pem)
            credential.chmod(0o600)
            public = key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
            digest = sha256(
                key.public_key().public_bytes(
                    serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
                )
            ).hexdigest()
            del key, pem
            common = [
                'docker',
                'run',
                '--rm',
                '-i',
                '--pull',
                'never',
                '--read-only',
                '--user',
                '1000:1000',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--log-driver',
                'none',
                '--mount',
                f'type=bind,source={ROOT},target=/workspace/kaori,readonly',
                '--workdir',
                '/workspace/kaori',
                '--entrypoint',
                'python',
            ]
            script = """import json,sys
from dataclasses import asdict
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from app.integrations.secrets_management.secrets_pki.providers.openbao import native_provider_metadata_identity as m
p,c=sys.argv[1:3];purpose='independent_clock_reference'
key=load_pem_public_key(sys.stdin.buffer.read())
_,policy,mount,native_key=m.provider_metadata_contract(p,purpose)
print(json.dumps(dict(enrollment=asdict(m.provider_metadata_enrollment(project=p,purpose=purpose,cluster_id=c,public_key=key)),policy=policy,acl=m.provider_metadata_policy(p,purpose),mount=mount,key=native_key,authority_ref=m.provider_metadata_reference(p,purpose,c))))
"""
            built = subprocess.run(
                [*common, '--network', 'none', tool, '-B', '-c', script, project, provider.cluster],
                input=public,
                capture_output=True,
                timeout=30,
            )
            require(built.returncode == 0)
            config = json.loads(built.stdout)

            def bao(args, payload=b''):
                result = provider.bao(args, token=provider.root, payload=payload)
                require(result.returncode == 0)
                return result.stdout

            mount, name = config['mount'], config['key']
            bao(['secrets', 'enable', '-path=' + mount, 'transit'])
            for k in (name, 'dns-source'):
                bao(
                    [
                        'write',
                        '-format=json',
                        mount + '/keys/' + k,
                        'type=ed25519',
                        'exportable=false',
                        'allow_plaintext_backup=false',
                    ]
                )
            native = json.loads(bao(['read', '-format=json', mount + '/keys/' + name]))['data']
            pin = base64.b64decode(native['keys']['1']['public_key'], validate=True).hex()
            provision_script = """import sys,json
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport,KV2TransportPolicy
from scripts.devcontainer.native_provider_metadata_install import plan_provider_metadata,provision_provider_metadata
p=json.load(sys.stdin)
plan=plan_provider_metadata(project=p['project'],cluster_id=p['cluster'],purpose=p['purpose'],provider_public_key=p['pin'],source_fingerprint=p['source'],workload=load_pem_public_key(p['public'].encode()))
transport=KV2HTTPTransport(endpoint='https://secret-store:8200',policy=KV2TransportPolicy(provider_label='OpenBao',allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE'))
def run(approved):
    return provision_provider_metadata(transport=transport,root=p['root'],plan=plan,authority_current=lambda ref:approved and ref==plan.fingerprint)
try:
    run(False)
except ValueError:
    pass
else:
    raise SystemExit('Unapproved native role was installed')
result=run(True)
try:
    run(True)
except ValueError:
    pass
else:
    raise SystemExit('Existing native role was silently replaced')
print(json.dumps(result))
"""
            provisioned = subprocess.run(
                [
                    *common,
                    '--network',
                    network,
                    '--mount',
                    f'type=bind,source={provider.ca},target=/run/kaori/operator-ca.crt,readonly',
                    '-e',
                    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                    '-e',
                    'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
                    tool,
                    '-B',
                    '-c',
                    provision_script,
                ],
                input=canonical(
                    dict(
                        project=project,
                        cluster=provider.cluster,
                        purpose=PURPOSE,
                        pin=pin,
                        source=sha256(b'disposable native source').hexdigest(),
                        public=public.decode('ascii'),
                        root=provider.root,
                    )
                ),
                capture_output=True,
                timeout=90,
            )
            require(provisioned.returncode == 0)
            installed = json.loads(provisioned.stdout)
            require(
                installed
                == dict(
                    purpose=PURPOSE,
                    public_key=pin,
                    authority_ref=config['authority_ref'],
                    workload_public_sha256=digest,
                    execution_authorized=False,
                    mutation_authorized=False,
                )
            )
            print(
                'NATIVE_PROVIDER_METADATA_INSTALL=PASS; actual create-only role, unapproved/repeated refused, existing pin unchanged',
                flush=True,
            )
            # Exact metadata role only. Root is revoked before the actual reader.
            root = provider.root
            require(provider.bao(['token', 'revoke', '-self'], token=root).returncode == 0)
            provider.root = None
            request = dict(
                project=project,
                purpose=PURPOSE,
                cluster_id=provider.cluster,
                expected_public_sha256=digest,
                public_key=pin,
                authority_ref=config['authority_ref'],
            )
            cmd = [
                *common,
                '--network',
                network,
                '--mount',
                f'type=bind,source={credential},target=/run/kaori/native-provider-metadata/identity.pem,readonly',
                '--mount',
                f'type=bind,source={provider.ca},target=/run/kaori/operator-ca.crt,readonly',
                '-e',
                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                '-e',
                'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
                tool,
                '-B',
                '-m',
                'scripts.devcontainer.native_provider_metadata_job',
            ]
            raw = canonical(request) + b'\n'
            actual = subprocess.run(cmd, input=raw * 2, capture_output=True, timeout=60)
            require(actual.returncode == 0)
            expected = canonical({'value': dict(public_key=pin, authority_ref=config['authority_ref'])}) + b'\n'
            require(actual.stdout == expected * 2)
            print(
                'NATIVE_PROVIDER_METADATA_JWT=PASS; actual TLS, exact version 1, cross-role denied, warm same workload',
                flush=True,
            )
            changed = canonical(dict(request, purpose='dns_resolution')) + b'\n'
            result = subprocess.run(cmd, input=raw + changed, capture_output=True, timeout=60)
            require(result.returncode != 0 and result.stdout == expected)
            wrong = canonical(dict(request, expected_public_sha256='0' * 64)) + b'\n'
            refused = subprocess.run(cmd, input=wrong, capture_output=True, timeout=60)
            require(refused.returncode != 0 and not refused.stdout)
            print(
                'NATIVE_PROVIDER_METADATA_DRIFT=REFUSED; changed role and workload pin; no signing or execution',
                flush=True,
            )
    finally:
        provider.close()
        data = json.loads(docker('network', 'inspect', ident))[0]
        require(
            data['Id'] == ident
            and data['Name'] == network
            and data['Labels'][LABEL] == nonce
            and not data['Containers']
        )
        require(docker('network', 'rm', ident) == ident)
        print('NATIVE_PROVIDER_METADATA_FIXTURE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    main()
