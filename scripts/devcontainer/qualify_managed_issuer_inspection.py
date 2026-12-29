"""Disposable real OpenBao qualification of managed issuer inspection.

Run only on the trusted Docker host. Creates a unique internal network and
in-memory TLS provider; does not accept an existing target. Synthetic recovery
and client keys never leave fixture subprocess memory or fixture tmpfs.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from scripts.devcontainer.managed_issuer_protocol import run_public_possession_process
from scripts.devcontainer.qualify_native_proxy import generate_certificates
from scripts.devcontainer.qualify_runtime_workload_native import IMAGE

APP_IMAGE = 'sha256:09755a9ad4b0d1d575d1a34bc10f0cfc108709db6a05662b560f4e21d52600bd'
PRIVATE = '/run/kaori-managed-fixture'
SERVER = f"""disable_mlock = true
api_addr = "https://secret-store:8200"
storage "inmem" {{}}
listener "tcp" {{
  address = "0.0.0.0:8200"
  tls_cert_file = "{PRIVATE}/server.crt"
  tls_key_file = "{PRIVATE}/server.key"
  tls_client_ca_file = "{PRIVATE}/ca.crt"
  tls_disable_client_certs = false
}}
"""
OPERATOR = r"""
import base64, json, os, time
from hashlib import sha256
from pathlib import Path
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
from scripts.devcontainer.managed_issuer_installation import inspection_identity_plan, reconcile_managed_inspection, possession_identity_plan, reconcile_managed_possession

assert os.environ['APP_ENV'] == 'development'
transport = KV2HTTPTransport(endpoint='https://secret-store:8200', policy=KV2TransportPolicy(provider_label='OpenBao', allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS', ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE'))
for _ in range(30):
    try:
        status, health = transport._request('/v1/sys/health')
        if status == 501 and health.get('initialized') is False and health.get('version') == '2.7.3':
            break
        if health.get('initialized') is True:
            raise SystemExit(1)
    except ValueError:
        pass
    time.sleep(1)
else:
    raise SystemExit(1)
status, init = transport._request('/v1/sys/init', method='PUT', payload={'secret_shares': 1, 'secret_threshold': 1})
assert status == 200
root = init['root_token']
assert transport._request('/v1/sys/unseal', method='PUT', payload={'key': init['keys_base64'][0]})[0] == 200
del init
status, health = transport._request('/v1/sys/health')
assert status == 200 and health['sealed'] is False
cluster = health['cluster_id']
assert transport._request('/v1/sys/mounts/kaori-x300-issuer', method='POST', token=root, payload={'type':'transit'})[0] in (200,204)
assert transport._request('/v1/kaori-x300-issuer/keys/kubespray-issuer', method='POST', token=root, payload={'type':'ed25519','derived':False,'exportable':False,'allow_plaintext_backup':False})[0] in (200,204)
status, value = transport._request('/v1/kaori-x300-issuer/keys/kubespray-issuer', token=root)
assert status == 200
public = base64.b64decode(value['data']['keys']['1']['public_key'])
binding = TransitIssuerBinding('openbao', 'https://secret-store:8200', cluster, '', 'kaori-x300-issuer', 'kubespray-issuer', 1, sha256(public).hexdigest())
plan = inspection_identity_plan(Path('/tmp/owner.crt').read_text(), Path('/tmp/checker.crt').read_text())
possession = possession_identity_plan(plan, Path('/tmp/possession.crt').read_text())
# Create a synthetic secret that neither inspection role may access.
assert transport._request('/v1/sys/mounts/fixture', method='POST', token=root, payload={'type':'kv','options':{'version':'2'}})[0] in (200,204)
# Confirm the disposable KV mount is readable before its first fixture write.
for _ in range(20):
    if transport._request('/v1/sys/mounts/fixture', token=root)[0] == 200:
        break
    time.sleep(0.25)
else:
    raise AssertionError('Synthetic mount readback unavailable.')
assert transport._request('/v1/fixture/data/private', method='POST', token=root, payload={'data':{'sample':'synthetic-only'}})[0] in (200,204)
# Synthetic separate deployment custody. Native Transit never receives this key.
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import canonical_statement
from app.secrets_pki.credential_issuer_resolution import IssuerPossessionChallenge, IssuerResolutionTarget, issuer_possession_statement
from app.secrets_pki.issuer_authority import deployment_identity_ref
now=datetime.now(UTC)
scope=CredentialIssuerScope(1,'openbao','','kaori-automation','')
scope=replace(scope,deployment_ref=deployment_identity_ref(scope,binding))
root_key=Ed25519PrivateKey.generate()
keyfile=Path('/tmp/fixture-deployment.key')
keyfile.write_bytes(root_key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
keyfile.chmod(0o600)
public_dir=Path('/run/kaori/issuer-authority')
(public_dir/'root.pub').write_bytes(root_key.public_key().public_bytes_raw().hex().encode())
(public_dir/'root.pub').chmod(0o444)
payload={'schema':'kaori.secrets.issuer_deployment.v1','state':'active','scope':asdict(scope),'transit':asdict(binding),'key_sha256':binding.key_sha256,'source_owner_id':1,'checker_id':2,'issued_at':(now-timedelta(seconds=1)).isoformat(),'expires_at':(now+timedelta(hours=1)).isoformat()}
receipt=canonical_statement({'payload':payload,'signature':root_key.sign(canonical_statement(payload)).hex()})
receipt_file=public_dir/f'deployment-{scope.deployment_ref}.json'
receipt_file.write_bytes(receipt); receipt_file.chmod(0o444)
expected=IssuerPossessionChallenge(IssuerResolutionTarget(1,'openbao','',scope.mount,scope.deployment_ref,3),binding.key_sha256,sha256(os.urandom(32)).hexdigest(),1,now,now+timedelta(minutes=5))
bundle={'possession':json.loads(issuer_possession_statement(expected)),'public_key_hex':public.hex(),'key_version':1,'deployment_evidence_ref':sha256(receipt).hexdigest(),'checker_id':2}
Path('/tmp/fixture-pending.json').write_bytes(canonical_statement(bundle))
# Synthetic one-time upgrade is signed by the fixture deployment root.
upgrade_payload={'schema':'kaori.secrets.managed_issuer_upgrade.v1','state':'active',
    'project':'kaori-dev-fresh-vscode-0123456789abcdef','source_sha':'a'*40,'installed_source_sha':'c'*40,'cluster_id':cluster,
    'scope':asdict(scope),'deployment_evidence_ref':sha256(receipt).hexdigest(),'key_sha256':binding.key_sha256,
    'certificates':{'owner':plan[0].certificate,'checker':plan[1].certificate,'possession':possession.certificate},
    'issued_at':now.isoformat(),'expires_at':(now+timedelta(minutes=10)).isoformat()}
upgrade={'payload':upgrade_payload,'signature':root_key.sign(canonical_statement(upgrade_payload)).hex()}
# Only synthetic disposable root crosses the private fixture process pipe;
# never print the captured response or preserve it on disk.
print(json.dumps({'cluster':cluster,'public_sha256':binding.key_sha256,'bundle':bundle,'upgrade':upgrade,'fixture_root':root}))
"""
UPGRADE = r"""
import json,sys
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from scripts.managed_issuer_upgrade_recovery import ManagedIssuerUpgradeRecovery
packet=json.load(sys.stdin)
root=packet.pop('fixture_root')
transport=KV2HTTPTransport(endpoint='https://secret-store:8200',policy=KV2TransportPolicy(provider_label='OpenBao',allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE'))
recovery=ManagedIssuerUpgradeRecovery(packet['cluster'],'kaori-dev-fresh-vscode-0123456789abcdef','a'*40,packet['upgrade'],installed_source='c'*40)
try:
    recovery.enroll(transport,root)
    # A separate new adapter instance must reconcile the same existing roles
    # without key change, demonstrating absent-only idempotence.
    ManagedIssuerUpgradeRecovery(packet['cluster'],recovery.project,recovery.source,packet['upgrade'],installed_source='c'*40).enroll(transport,root)
finally:
    assert transport._request('/v1/auth/token/revoke-self',method='POST',token=root,payload={})[0] in (200,204)
    assert transport._request('/v1/auth/token/lookup-self',token=root)[0]==403
    del root
recovery.present(transport)
"""
CONSUMER = r"""
import json, os, sys, time
from dataclasses import replace
import requests
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.native_issuer_inspection import observe_managed_issuer
from hashlib import sha256
pin = json.loads(sys.argv[1])
binding = TransitIssuerBinding('openbao','https://secret-store:8200',pin['cluster'],'','kaori-x300-issuer','kubespray-issuer',1,pin['public_sha256'])
for purpose, port in (('owner',8102),('checker',8103)):
    for _ in range(30):
        try:
            observed = observe_managed_issuer(binding,purpose=purpose)
            break
        except SecretProviderError:
            time.sleep(1)
    else:
        raise SystemExit(1)
    assert observed.binding == binding and sha256(bytes.fromhex(observed.public_key_hex)).hexdigest()==binding.key_sha256
    with requests.Session() as session:
        session.trust_env=False
        for method,path,payload in [
            ('POST','kaori-x300-issuer/sign/kubespray-issuer',{'input':'c3ludGhldGlj'}),
            ('POST','kaori-x300-issuer/keys/kubespray-issuer/rotate',{}),
            ('GET','kaori-x300-issuer/export/signing-key/kubespray-issuer',None),
            ('GET','fixture/data/private',None),
            ('POST','auth/token/create-orphan',{'policies':['root']}),
        ]:
            response=session.request(method,f'http://127.0.0.1:{port}/v1/{path}',headers={'X-Vault-Request':'true'},json=payload,allow_redirects=False,timeout=5)
            assert response.status_code == 403
    for refused in (replace(binding,key_name='wrong'),replace(binding,cluster_id='00000000-0000-4000-8000-000000000001'),replace(binding,key_sha256='0'*64)):
        try:
            observe_managed_issuer(refused,purpose=purpose)
        except SecretProviderError:
            pass
        else:
            raise SystemExit(1)
    print(f'MANAGED_{purpose.upper()}_EXACT_READ_AND_NEGATIVES=PASS',flush=True)
# The web namespace cannot reach the independently isolated signer listener.
try:
    with requests.Session() as session:
        session.trust_env=False
        session.get('http://127.0.0.1:8104/v1/sys/health',timeout=1)
except requests.RequestException:
    pass
else:
    raise SystemExit(1)
from scripts.devcontainer.issuer_custody import _expected
from app.secrets_pki.issuer_authority import resolve_delivered_possession
from datetime import UTC,datetime
expected=_expected(pin['bundle'])
observed=observe_managed_issuer(binding,purpose='checker')
assert resolve_delivered_possession(expected,checker_id=2,observation=observed,now=datetime.now(UTC)) is not None
assert resolve_delivered_possession(expected,checker_id=1,observation=observed,now=datetime.now(UTC)) is None
print('MANAGED_PUBLIC_EVIDENCE_READONLY_AND_SIGNER_ISOLATION=PASS',flush=True)
"""


SIGNER = r"""
import json, sys, time
from datetime import UTC,datetime
import requests
from app.access.scope_policy import CredentialIssuerScope
from app.integrations.secrets_management.secrets_pki.providers.openbao.native_issuer_inspection import _token
from app.secrets_pki.issuer_authority import resolve_deployment_authority
from scripts.devcontainer.managed_issuer_possession import sign_current_issuer_possession,_request
bundle=json.loads(sys.argv[1])
target=bundle['possession']['target']
scope=CredentialIssuerScope(target['integration_instance_id'],target['provider_key'],target['provider_namespace'],target['mount'],target['deployment_ref'])
def authority():
    return resolve_deployment_authority(scope,now=datetime.now(UTC))
with requests.Session() as session:
    session.trust_env=False
    for _ in range(30):
        try:
            _token(_request(session,'auth/token/lookup-self').get('data'),'possession')
            break
        except ValueError:
            time.sleep(1)
    else:
        raise SystemExit(1)
    # Negative capabilities of the signer itself; only exact enrolled Transit sign is allowed.
    for method,path,payload in [('POST','kaori-x300-issuer/sign/other',{'input':'c3ludGhldGlj'}),('POST','kaori-x300-issuer/keys/kubespray-issuer/rotate',{}),('GET','fixture/data/private',None),('POST','auth/token/create-orphan',{'policies':['root']})]:
        assert session.request(method,'http://127.0.0.1:8104/v1/'+path,headers={'X-Vault-Request':'true'},json=payload,timeout=5,allow_redirects=False).status_code==403
assert authority() is not None
print('MANAGED_POSSESSION_ROLE_READY=PASS')
"""
PUBLISHER = r"""
import json,sys
from pathlib import Path
from datetime import UTC,datetime
from hashlib import sha256
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import canonical_statement
from app.secrets_pki.issuer_authority import DeploymentAuthority,inspect_signed_authority,_deployment_fields
from scripts.devcontainer.issuer_custody import make_custody_payload,install_custody,published_possession_digest
from scripts.devcontainer.managed_issuer_publication import publish_current_issuer_evidence
public_dir=Path('/run/kaori/issuer-authority')
def pending():
    return json.loads(Path('/tmp/fixture-pending.json').read_bytes())
target=pending()['possession']['target']
scope=CredentialIssuerScope(target['integration_instance_id'],target['provider_key'],target['provider_namespace'],target['mount'],target['deployment_ref'])
def authority():
    raw=(public_dir/f'deployment-{scope.deployment_ref}.json').read_bytes()
    pin=(public_dir/'root.pub').read_bytes()
    value=inspect_signed_authority(raw,pin,schema='kaori.secrets.issuer_deployment.v1',now=datetime.now(UTC))
    if value is None:
        return None
    binding=_deployment_fields(value[0],scope)
    if binding is None:
        return None
    return DeploymentAuthority(scope,binding,value[0]['source_owner_id'],value[0]['checker_id'],value[1],value[2],value[3])
key=load_pem_private_key(Path('/tmp/fixture-deployment.key').read_bytes(),password=None)
assert key.public_key().public_bytes_raw().hex().encode()==(public_dir/'root.pub').read_bytes()
proof=json.loads(sys.argv[1])['native_proof']
steps=[]
def sign_native(bundle):
    assert bundle==pending()
    steps.append('native')
    return proof
def sign_custody(payload):
    steps.append('custody')
    return canonical_statement({'payload':payload,'signature':key.sign(canonical_statement(payload)).hex()})
def publish(bundle,signature,payload,signed,now):
    steps.append('publish')
    return install_custody(bundle,signature,payload,signed,public_dir,now=now)
args=dict(read_pending=pending,read_authority=authority,read_published=lambda bundle,now:published_possession_digest(bundle,public_dir,now=now),native_sign=sign_native,qualify_custody=lambda bundle,signature,now:make_custody_payload(bundle,signature,public_dir,now=now),independent_sign=sign_custody,publish=publish)
result=publish_current_issuer_evidence(**args)
assert result==publish_current_issuer_evidence(**args) and steps==['native','custody','publish']
print('MANAGED_INDEPENDENT_CUSTODY_PUBLICATION_AND_IDEMPOTENCE=PASS')
"""


def _run(args: list[str], data: bytes = b'', timeout: int = 120) -> bytes:
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        # Only fixed traceback line numbers and class names, never provider bodies or credentials.
        lines = re.findall(rb'File "<stdin>", line ([0-9]+)', result.stderr)
        classes = re.findall(rb'^([A-Za-z_][A-Za-z_0-9]*Error):', result.stderr, re.M)
        if lines or classes:
            print('MANAGED_FIXTURE_DIAGNOSTIC=' + (','.join(x.decode() for x in lines[-2:] + classes[-1:])), flush=True)
        raise RuntimeError('Disposable fixture command refused.')
    return result.stdout


def _proxy(purpose: str, port: int) -> str:
    return f"""vault {{
  address = "https://secret-store:8200"
  ca_cert = "{PRIVATE}/ca.crt"
  retry {{ num_retries = -1 }}
}}
auto_auth {{
  method "cert" {{
    mount_path = "auth/kaori-issuer-{purpose}-cert"
    config = {{
      name = "{purpose}"
      ca_cert = "{PRIVATE}/ca.crt"
      client_cert = "{PRIVATE}/client.crt"
      client_key = "{PRIVATE}/client.key"
      reload = true
    }}
  }}
}}
api_proxy {{ use_auto_auth_token = "force" }}
listener "tcp" {{
  address = "127.0.0.1:{port}"
  tls_disable = true
  require_request_header = true
}}
"""


def main() -> int:
    stage = 'LOCAL_DOCKER'
    names: list[str] = []
    network = 'kaori-managed-issuer-fixture-' + uuid4().hex[:12]
    network_created = False
    volume = network + '-authority'
    volume_created = False
    try:
        if (
            os.getenv('DOCKER_HOST')
            or os.getenv('DOCKER_TLS_VERIFY')
            or not _run(['docker', 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'])
            .strip()
            .startswith(b'unix:///')
        ):
            raise RuntimeError('Local Docker required.')
        for image in (IMAGE, APP_IMAGE, 'postgres:16'):
            _run(['docker', 'image', 'inspect', image])
        root = Path(__file__).resolve().parents[2]
        stage = 'ISOLATED_NETWORK'
        _run(['docker', 'network', 'create', '--internal', network])
        network_created = True
        _run(['docker', 'volume', 'create', '--label', 'kaori.fixture=managed-issuer', volume])
        volume_created = True

        def launch(
            suffix: str,
            image: str,
            network_mode: str,
            *,
            application: bool = False,
            alias: str = '',
            authority_write: bool = False,
        ) -> str:
            name = network + '-' + suffix
            command = [
                'docker',
                'run',
                '--rm',
                '-d',
                '--pull',
                'never',
                '--name',
                name,
                # Source-bearing developer images may inherit the actual
                # workspace Compose labels. The unique fixture labels must
                # override these before a container can become observable.
                '--label',
                'com.docker.compose.project=' + network,
                '--label',
                'com.docker.compose.service=' + suffix,
                '--network',
                network_mode,
                '--read-only',
                '--tmpfs',
                f'{PRIVATE}:rw,noexec,nosuid,nodev,size=32m,mode=1777',
                '--tmpfs',
                '/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--entrypoint',
                '/bin/sh',
            ]
            if application:
                command += [
                    '--mount',
                    f'type=bind,src={root / "app"},dst=/candidate/app,readonly',
                    '--mount',
                    f'type=bind,src={root / "scripts"},dst=/candidate/scripts,readonly',
                    '--mount',
                    f'type=bind,src={root / "tests/integrations"},dst=/candidate/tests/integrations,readonly',
                    '-w',
                    '/candidate',
                    '-e',
                    'APP_ENV=development',
                    '-e',
                    'FLASK_SKIP_DOTENV=1',
                    '-e',
                    'PYTHONDONTWRITEBYTECODE=1',
                    '-e',
                    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                    '-e',
                    'INTEGRATION_OPENBAO_CA_BUNDLE=/tmp/ca.crt',
                ]
            if application:
                command += [
                    '--mount',
                    f'type=volume,src={volume},dst=/run/kaori/issuer-authority,volume-nocopy'
                    + ('' if authority_write else ',readonly'),
                ]
                if authority_write:
                    command += ['--user', '0:0']
            if alias:
                command += ['--network-alias', alias]
            cid = _run(command + [image, '-ec', 'while :; do sleep 60; done']).decode().strip()
            if not re.fullmatch(r'[a-f0-9]{64}', cid):
                raise RuntimeError('Invalid fixture container.')
            names.append(cid)
            meta = json.loads(_run(['docker', 'inspect', cid]))[0]
            host = meta['HostConfig']
            if (
                host['Privileged']
                or not host['ReadonlyRootfs']
                or host.get('PortBindings')
                or host['NetworkMode'] != network_mode
                or meta['Config']['Labels'].get('com.docker.compose.project') != network
                or meta['Config']['Labels'].get('com.docker.compose.service') != suffix
            ):
                raise RuntimeError('Fixture isolation mismatch.')
            return cid

        stage = 'POSTGRES_FIXTURE'
        pg = (
            _run(
                [
                    'docker',
                    'run',
                    '--rm',
                    '-d',
                    '--pull',
                    'never',
                    '--network',
                    network,
                    '--network-alias',
                    'postgres',
                    '--name',
                    network + '-postgres',
                    '--label',
                    'com.docker.compose.project=' + network,
                    '--label',
                    'com.docker.compose.service=postgres',
                    '-e',
                    'POSTGRES_PASSWORD=fixture-only',
                    '-e',
                    'POSTGRES_DB=issuer_fixture',
                    'postgres:16',
                ]
            )
            .decode()
            .strip()
        )
        if not re.fullmatch(r'[a-f0-9]{64}', pg):
            raise RuntimeError('Invalid fixture database.')
        names.append(pg)
        provider = launch('provider', IMAGE, network, alias='secret-store')
        operator = launch('operator', APP_IMAGE, network, application=True, authority_write=True)
        consumer = launch('consumer', APP_IMAGE, network, application=True)
        signer = launch('signer-job', APP_IMAGE, network, application=True)
        proxies = {purpose: launch(purpose, IMAGE, 'container:' + consumer) for purpose in ('owner', 'checker')}
        proxies['possession'] = launch('possession', IMAGE, 'container:' + signer)

        def put(cid: str, path: str, value: bytes) -> None:
            _run(['docker', 'exec', '-i', cid, '/bin/sh', '-ec', 'umask 077; cat > "$1"', 'fixture', path], value)

        stage = 'SYNTHETIC_TLS'
        with tempfile.TemporaryDirectory(prefix='kaori-managed-fixture-') as temp:
            directory = Path(temp)
            generate_certificates(directory)
            ext = directory / 'server.ext'
            ext.write_text(
                ext.read_text().replace('subjectAltName=IP:127.0.0.1', 'subjectAltName=IP:127.0.0.1,DNS:secret-store')
            )
            _run(
                [
                    'openssl',
                    'x509',
                    '-req',
                    '-in',
                    str(directory / 'server.csr'),
                    '-CA',
                    str(directory / 'ca.crt'),
                    '-CAkey',
                    str(directory / 'ca.key'),
                    '-CAcreateserial',
                    '-out',
                    str(directory / 'server.crt'),
                    '-days',
                    '1',
                    '-extfile',
                    str(ext),
                ]
            )
            for name in ('ca.crt', 'server.crt', 'server.key'):
                put(provider, PRIVATE + '/' + name, (directory / name).read_bytes())
            ca = (directory / 'ca.crt').read_bytes()
            put(operator, '/tmp/ca.crt', ca)
            for purpose, leaf in (('owner', 'reader'), ('checker', 'replacement'), ('possession', 'registration-new')):
                put(operator, '/tmp/' + purpose + '.crt', (directory / (leaf + '.crt')).read_bytes())
                put(proxies[purpose], PRIVATE + '/ca.crt', ca)
                for ext in ('crt', 'key'):
                    put(proxies[purpose], PRIVATE + '/client.' + ext, (directory / (leaf + '.' + ext)).read_bytes())
        put(provider, PRIVATE + '/server.hcl', SERVER.encode())
        stage = 'NATIVE_INSTALLER_READBACK'
        _run(
            [
                'docker',
                'exec',
                '-d',
                provider,
                '/bin/sh',
                '-ec',
                f'exec bao server -config={PRIVATE}/server.hcl >{PRIVATE}/server.log 2>&1',
            ]
        )
        result = json.loads(
            _run(['docker', 'exec', '-i', operator, 'python', '-B', '-'], OPERATOR.encode(), timeout=180)
        )
        if set(result) != {'cluster', 'public_sha256', 'bundle', 'upgrade', 'fixture_root'} or not re.fullmatch(
            '[a-f0-9]{64}', result['public_sha256']
        ):
            raise RuntimeError('Fixture readback invalid.')
        stage = 'EXISTING_KEY_SIGNED_UPGRADE'
        put(signer, '/tmp/ca.crt', ca)
        # Never send synthetic recovery root to console, source files, or logs.
        upgrade_packet = {
            'cluster': result['cluster'],
            'upgrade': result.pop('upgrade'),
            'fixture_root': result.pop('fixture_root'),
        }
        # Script and intake are delivered separately: environment carries no credential.
        put(signer, '/tmp/upgrade.py', UPGRADE.encode())
        upgrade_status = (
            _run(
                [
                    'docker',
                    'exec',
                    '-i',
                    '-e',
                    'APP_ENV=production',
                    '-e',
                    'KAORI_LOCAL_ISSUER_RECOVERY=1',
                    '-e',
                    'PYTHONPATH=/candidate',
                    signer,
                    'python',
                    '-B',
                    '/tmp/upgrade.py',
                ],
                json.dumps(upgrade_packet).encode(),
                timeout=180,
            )
            .decode()
            .strip()
        )
        del upgrade_packet
        if (
            upgrade_status
            != 'NATIVE_MANAGED_ISSUER_IDENTITIES=PASS; temporary recovery authority retired; existing key preserved.'
        ):
            raise RuntimeError('Fixture managed upgrade refused.')
        print(upgrade_status, flush=True)
        print('MANAGED_NATIVE_CREATE_ONLY_READBACK_AND_ROOT_RETIREMENT=PASS', flush=True)
        stage = 'READER_PROXIES'
        for purpose, port in (('owner', 8102), ('checker', 8103), ('possession', 8104)):
            cid = proxies[purpose]
            put(cid, PRIVATE + '/proxy.hcl', _proxy(purpose, port).encode())
            _run(
                [
                    'docker',
                    'exec',
                    '-d',
                    cid,
                    '/bin/sh',
                    '-ec',
                    f'exec bao proxy -config={PRIVATE}/proxy.hcl >{PRIVATE}/proxy.log 2>&1',
                ]
            )
        # The committed challenge is now created by the real PostgreSQL writer;
        # the synthetic operator challenge is replaced before any signature.
        stage = 'POSTGRES_COMMITTED_REQUEST'
        put(consumer, '/tmp/ca.crt', ca)
        fixture_command = [
            'docker',
            'exec',
            '-i',
            consumer,
            'python',
            '-B',
            '-m',
            'scripts.devcontainer.managed_issuer_pg_fixture',
        ]
        committed = json.loads(_run(fixture_command + ['request', json.dumps(result)], timeout=180))
        result['bundle'] = committed
        put(operator, '/tmp/fixture-pending.json', json.dumps(committed).encode())
        print('MANAGED_POSTGRES_OWNER_COMMITTED_REQUEST=PASS', flush=True)
        stage = 'EXACT_NATIVE_POSSESSION'
        ready = (
            _run(
                ['docker', 'exec', '-i', signer, 'python', '-B', '-', json.dumps(result['bundle'])],
                SIGNER.encode(),
                timeout=180,
            )
            .decode()
            .strip()
        )
        if ready != 'MANAGED_POSSESSION_ROLE_READY=PASS':
            raise RuntimeError('Fixture signer role not qualified.')

        def pending_readback():
            raw = _run(fixture_command + ['observe', json.dumps(result)])
            return json.loads(raw)

        stage = 'INSTALLER_READONLY_HEALTH'
        before = pending_readback()
        assert before == result['bundle']
        target = before['possession']['target']
        for role, cid in (('readers', consumer), ('possession', signer)):
            packet = {
                'role': role,
                'issuer_instance_id': target['integration_instance_id'],
                'deployment_ref': target['deployment_ref'],
                'cluster_id': result['cluster'],
                'key_sha256': result['public_sha256'],
                'source_owner_id': before['possession']['source_owner_id'],
                'checker_id': before['checker_id'],
            }
            # Verify only public metadata from the exact role namespace.
            payload = json.dumps(packet, sort_keys=True, separators=(',', ':')).encode('ascii')
            response = json.loads(
                _run(
                    ['docker', 'exec', '-i', cid, 'python', '-B', '-m', 'scripts.devcontainer.managed_issuer_health'],
                    payload,
                    timeout=30,
                )
            )
            if response != {'schema': 'kaori.issuer.health.v1', 'role': role, 'status': 'qualified'}:
                raise RuntimeError('Fixture health probe refused.')
        if pending_readback() != before:
            raise RuntimeError('Read-only health changed the committed request.')
        print('MANAGED_INSTALLER_READONLY_HEALTH_ALL_THREE_ROLES=PASS', flush=True)
        stage = 'EXACT_NATIVE_POSSESSION'
        proof = {
            'native_proof': run_public_possession_process(
                [
                    'docker',
                    'exec',
                    '-i',
                    '-e',
                    'KAORI_MANAGED_POSSESSION_JOB=1',
                    signer,
                    'python',
                    '-B',
                    '-m',
                    'scripts.devcontainer.managed_issuer_job',
                    result['bundle']['possession']['challenge_sha256'],
                ],
                expected=result['bundle'],
                read_pending=pending_readback,
            )
        }
        if set(proof) != {'native_proof'} or not re.fullmatch(r'vault:v1:[A-Za-z0-9+/]{86}==', proof['native_proof']):
            raise RuntimeError('Fixture possession result invalid.')
        print('MANAGED_NATIVE_POSSESSION_EXACT_AND_NEGATIVES=PASS', flush=True)
        stage = 'INDEPENDENT_CUSTODY_PUBLICATION'
        published = (
            _run(
                ['docker', 'exec', '-i', operator, 'python', '-B', '-', json.dumps(proof)],
                PUBLISHER.encode(),
                timeout=180,
            )
            .decode()
            .strip()
        )
        if published != 'MANAGED_INDEPENDENT_CUSTODY_PUBLICATION_AND_IDEMPOTENCE=PASS':
            raise RuntimeError('Fixture custody result invalid.')
        print(published, flush=True)
        stage = 'READER_READBACK'
        report = (
            _run(
                ['docker', 'exec', '-i', consumer, 'python', '-B', '-', json.dumps(result)],
                CONSUMER.encode(),
                timeout=180,
            )
            .decode()
            .strip()
            .splitlines()
        )
        if report != [
            'MANAGED_OWNER_EXACT_READ_AND_NEGATIVES=PASS',
            'MANAGED_CHECKER_EXACT_READ_AND_NEGATIVES=PASS',
            'MANAGED_PUBLIC_EVIDENCE_READONLY_AND_SIGNER_ISOLATION=PASS',
        ]:
            raise RuntimeError('Fixture result invalid.')
        for line in report:
            print(line, flush=True)
        stage = 'POSTGRES_CHECKER_APPROVAL'
        approval = _run(fixture_command + ['approve', json.dumps(result)], timeout=180).decode().strip()
        if approval != 'MANAGED_POSTGRES_CHECKER_COMMIT_AND_REPLAY_REFUSAL=PASS':
            raise RuntimeError('Fixture checker result invalid.')
        print(approval, flush=True)
        stage = 'EXISTING_NATIVE_AUTHORITY_SOURCE_REBIND'
        # Reuse this exact disposable native issuer and committed PostgreSQL
        # lifecycle. No new native root, key, grant, or workload identity.
        from datetime import UTC, datetime, timedelta

        from scripts.devcontainer.managed_issuer_host_controller import (
            activate_controller_permit,
            controller_activation_ready,
            install_controller_permit,
            read_controller_permit,
        )
        from scripts.devcontainer.managed_issuer_protocol import canonical_statement
        from scripts.devcontainer.managed_issuer_rebind import activate_rebind, prepare_rebind

        with tempfile.TemporaryDirectory(prefix='kaori-rebind-fixture-') as folder:
            custody = Path(folder)
            public_pin = _run(['docker', 'exec', operator, 'cat', '/run/kaori/issuer-authority/root.pub']).strip()
            (custody / 'root.pub').write_bytes(public_pin)
            (custody / 'root.pub').chmod(0o600)
            pin = bytes.fromhex(public_pin.decode())

            def fixture_sign(statement):
                # The synthetic deployment key remains in its isolated
                # operator container and is never exported from fixture RAM.
                return _run(
                    [
                        'docker',
                        'exec',
                        '-i',
                        operator,
                        'python',
                        '-B',
                        '-c',
                        'import sys; from pathlib import Path; from cryptography.hazmat.primitives.serialization import load_pem_private_key; '
                        'key=load_pem_private_key(Path("/tmp/fixture-deployment.key").read_bytes(),password=None); '
                        'sys.stdout.buffer.write(key.sign(sys.stdin.buffer.read()))',
                    ],
                    statement,
                )

            now = datetime.now(UTC)
            project = 'kaori-dev-fresh-vscode-0123456789abcdef'
            payload = {
                'schema': 'kaori.issuer.managed_controller.v1',
                'purpose': 'publish-issuer-evidence',
                'project': project,
                'source_sha': 'a' * 40,
                'workspace_image': APP_IMAGE,
                'job_image': 'sha256:' + 'b' * 64,
                'provider_image': 'sha256:' + 'c' * 64,
                'cluster_id': result['cluster'],
                'connection_id': 2,
                'issuer_instance_id': target['integration_instance_id'],
                'key_version': 1,
                'deployment_ref': target['deployment_ref'],
                'key_sha256': result['public_sha256'],
                'source_owner_id': before['possession']['source_owner_id'],
                'checker_id': before['checker_id'],
                'authority_volume': project + '-issuer-authority',
                'issued_at': now.isoformat(),
                'expires_at': (now + timedelta(minutes=10)).isoformat(),
            }
            raw = canonical_statement(
                {'payload': payload, 'signature': fixture_sign(canonical_statement(payload)).hex()}
            )
            install_controller_permit(custody, raw, project=project, source='a' * 40, now=now)
            predecessor = read_controller_permit(custody, project=project, source='a' * 40, now=now)
            activate_controller_permit(custody, predecessor)
            state = {'running': True}

            def qualify_existing():
                for role, cid in (('readers', consumer), ('possession', signer)):
                    packet = {
                        'role': role,
                        'issuer_instance_id': payload['issuer_instance_id'],
                        'deployment_ref': payload['deployment_ref'],
                        'cluster_id': payload['cluster_id'],
                        'key_sha256': payload['key_sha256'],
                        'source_owner_id': payload['source_owner_id'],
                        'checker_id': payload['checker_id'],
                    }
                    response = _run(
                        [
                            'docker',
                            'exec',
                            '-i',
                            cid,
                            'python',
                            '-B',
                            '-m',
                            'scripts.devcontainer.managed_issuer_health',
                        ],
                        canonical_statement(packet),
                        timeout=30,
                    )
                    if response != canonical_statement(
                        {'schema': 'kaori.issuer.health.v1', 'role': role, 'status': 'qualified'}
                    ):
                        raise RuntimeError('Existing role health refused.')
                return 'QUALIFIED'

            def idle():
                return pending_readback() is None

            receipt_path = '/run/kaori/issuer-authority/deployment-' + payload['deployment_ref'] + '.json'
            old_receipt = _run(['docker', 'exec', operator, 'cat', receipt_path])
            successor = prepare_rebind(
                directory=custody,
                previous=predecessor,
                pin=pin,
                project=project,
                target_source='b' * 40,
                target_image='sha256:' + 'd' * 64,
                now=now,
                qualify=qualify_existing,
                idle=idle,
                running=lambda: state['running'],
                sign=fixture_sign,
                stop=lambda: state.update(running=False),
                stopped=lambda: not state['running'],
                report=lambda outcome: None,
            )
            assert not controller_activation_ready(custody, successor)
            activate_rebind(
                directory=custody,
                previous=predecessor,
                target=successor,
                now=datetime.now(UTC),
                stopped=lambda: not state['running'],
                qualify=qualify_existing,
                idle=idle,
                activate=lambda: activate_controller_permit(custody, successor),
            )
            assert controller_activation_ready(custody, successor) and controller_activation_ready(custody, predecessor)
            assert successor.expires_at == predecessor.expires_at and idle()
            assert _run(['docker', 'exec', operator, 'cat', receipt_path]) == old_receipt
            print(
                'MANAGED_NATIVE_REBIND_SCOPE_HEALTH_IDLE=PASS; existing receipt unchanged; no native recovery repeated.',
                flush=True,
            )
        return 0
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
        print('MANAGED_ISSUER_FIXTURE=REFUSED; stage=' + stage, flush=True)
        return 1
    finally:
        for cid in reversed(names):
            subprocess.run(['docker', 'stop', cid], capture_output=True, check=False, timeout=30)
        if volume_created:
            subprocess.run(['docker', 'volume', 'rm', volume], capture_output=True, check=False, timeout=30)
        if network_created:
            subprocess.run(['docker', 'network', 'rm', network], capture_output=True, check=False, timeout=30)


if __name__ == '__main__':
    raise SystemExit(main())
