"""Real isolated TLS OpenBao authority bootstrap followed by provider key cohort.

VMware source and approval actor are fixture identities; this tests the actual
native custody operations, not any live independent network authority.
"""

import json
import secrets
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.integrations.combined_native_openbao_fixture_4800 import DisposableNativeProvider
from tests.integrations.combined_native_setup_host_mount_fixture_4800 import ROOT, WORKSPACE, docker, need, scope

LABEL = 'org.kaori.fixture.vmware-authority-key'

CHILD = """
import json,sys
from datetime import UTC,datetime
from scripts.devcontainer import native_vmware_authority_key as setup
from scripts.devcontainer import native_provider_key_bootstrap as keys
from scripts.devcontainer.combined_vmware_network_source import VMwareMember,VMwareSource
from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport,KV2TransportPolicy
from hashlib import sha256
p=json.load(sys.stdin)
s=NativeWitnessScope(**p['scope']);owner=bytes.fromhex(p['owner']);independent=p['independent']
members=tuple(VMwareMember(**m) for m in p['members'])
source=VMwareSource('a'*64,'b'*64,'c'*64,members)
clock=lambda:datetime.now(UTC)
issued=datetime.fromisoformat(p['issued']);expires=datetime.fromisoformat(p['expires'])
assets=tuple(m.asset_id for m in members)
def authority_plan():
 return setup.prepare_vmware_authority_key_plan(scope=s,source=source,read_scope=lambda:s,read_source=lambda:source,read_deployment_owner=lambda:owner,read_independent_owner_ref=lambda:independent,read_assets=lambda:assets,clock=clock,issued_at=issued,expires_at=expires)
def provider_plan():
 return keys.prepare_provider_key_batch(scope=s,assets=assets,read_scope=lambda:s,read_assets=lambda:assets,read_owner_key=lambda:owner,read_binding=binding,read_network_authority=lambda:authority,clock=clock,issued_at=issued,expires_at=expires)
def binding(purpose,asset):
 return LocalSourceBinding(purpose,asset,sha256(asset.encode()).hexdigest(),'d'*64,resolver_fingerprint='e'*64 if purpose=='dns_resolution' else None,principal='fixture' if purpose=='privileged_identity' else None,uid=1000 if purpose=='privileged_identity' else None,network_namespace_ref=sha256(('ns'+asset).encode()).hexdigest() if purpose=='network_path_policy' else None)
mode=p['mode']
if mode=='authority-plan':
 print(json.dumps(setup.authority_key_approval_payload(authority_plan())))
 sys.exit(0)
if mode=='provider-plan':
 a=p['authority'];authority=NetworkPolicyAuthority(bytes.fromhex(a['public_key']),a['authority_ref'],a['source_fingerprint'])
 print(json.dumps(keys.provider_key_approval_payload(provider_plan())))
 sys.exit(0)
transport=KV2HTTPTransport(endpoint='https://secret-store:8200',policy=KV2TransportPolicy(provider_label='OpenBao',allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE'))
if mode=='authority-create':
 args=dict(transport=transport,root=p['root'],plan=authority_plan(),read_current_plan=authority_plan,read_owner_pin=lambda:owner,read_approval_wire=lambda:bytes.fromhex(p['wire']),read_independent_owner_ref=lambda:independent,clock=clock)
 a=setup.provision_approved_vmware_authority_key(**args)
 try:setup.provision_approved_vmware_authority_key(**args)
 except ValueError:pass
 else:raise ValueError('authority replay accepted')
 print(json.dumps(a.public_payload()))
elif mode=='provider-create':
 a=p['authority'];authority=NetworkPolicyAuthority(bytes.fromhex(a['public_key']),a['authority_ref'],a['source_fingerprint'])
 args=dict(transport=transport,root=p['root'],plan=provider_plan(),read_current_plan=provider_plan,read_owner_pin=lambda:owner,read_approval_wire=lambda:bytes.fromhex(p['wire']),clock=clock)
 rows=keys.provision_approved_provider_key_batch(**args)
 assert len(rows)==4 and len({a['public_key'],*[row['public_key'] for row in rows.values()]})==5
 print(json.dumps({'provider_keys':len(rows)}))
else:raise ValueError('unknown fixture mode')
"""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def main():
    project = 'kaori-dev-fresh-vscode-' + secrets.token_hex(8)
    network = project + '_default'
    netid = docker('network', 'create', '--internal', '--label', LABEL + '=' + project, network)
    provider = DisposableNativeProvider(project, network)
    try:
        provider.start()
        # The stock disposable provider config already installs the audit device.
        result = provider.bao(['audit', 'list', '-format=json'], token=provider.root)
        need(result.returncode == 0)
        audit = json.loads(result.stdout)
        need(audit['kaori-operator/']['options']['file_path'] == '/openbao/audit/audit.jsonl')
        owner = Ed25519PrivateKey.generate()
        pin = owner.public_key().public_bytes_raw()
        image = docker('image', 'inspect', '--format', '{{.Id}}', WORKSPACE)
        s = scope(project, '1' * 40, image)
        s['cluster'] = provider.cluster
        now = datetime.now(UTC)
        packet = dict(
            scope=s,
            owner=pin.hex(),
            independent='2' * 64,
            members=[
                dict(asset_id=str(UUID(int=i + 1)), address=f'192.168.174.{i + 10}', nic_sha256=f'{i + 1:064x}')
                for i in range(3)
            ],
            issued=now.isoformat(),
            expires=(now + timedelta(minutes=10)).isoformat(),
        )

        def child(mode, **extra):
            native = mode.endswith('create')
            args = [
                'docker',
                'run',
                '--rm',
                '-i',
                '--network',
                network if native else 'none',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--read-only',
                '--log-driver',
                'none',
                '--user',
                '1000:1000',
                '--mount',
                f'type=bind,source={Path.cwd().resolve()},target={ROOT},readonly',
                '--workdir',
                str(ROOT),
            ]
            if native:
                args += [
                    '--mount',
                    f'type=bind,source={provider.ca},target=/run/kaori/operator-ca.crt,readonly',
                    '-e',
                    'APP_ENV=development',
                    '-e',
                    'KAORI_LOCAL_RECOVERY_TARGET=' + project,
                    '-e',
                    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                    '-e',
                    'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
                ]
                extra['root'] = provider.root
            r = subprocess.run(
                args + ['--entrypoint', 'python', image, '-B', '-c', CHILD],
                input=canonical(dict(packet, mode=mode, **extra)),
                capture_output=True,
                timeout=120,
            )
            if r.returncode:
                # Only bounded refusal category; root and raw traces never printed.
                print('NATIVE_AUTHORITY_FIXTURE_PHASE_REFUSED=' + mode, flush=True)
                raise ValueError('Disposable authority fixture refused')
            return json.loads(r.stdout)

        body = child('authority-plan')
        wire = canonical(dict(payload=body, signature=owner.sign(canonical(body)).hex()))
        authority = child('authority-create', wire=wire.hex())
        print('DISPOSABLE_NATIVE_NETWORK_AUTHORITY_KEY=PASS; one non-exportable key; replay refused', flush=True)
        body = child('provider-plan', authority=authority)
        wire = canonical(dict(payload=body, signature=owner.sign(canonical(body)).hex()))
        result = child('provider-create', authority=authority, wire=wire.hex())
        need(result == {'provider_keys': 4})
        print(
            'DISPOSABLE_NATIVE_PROVIDER_KEY_COHORT=PASS; four distinct keys; no signer role, grant or registration',
            flush=True,
        )
    finally:
        provider.close()
        info = json.loads(docker('network', 'inspect', network))[0]
        need(info['Id'] == netid and info['Labels'][LABEL] == project and not info.get('Containers'))
        need(docker('network', 'rm', network) == network)
        print('DISPOSABLE_VMWARE_AUTHORITY_NETWORK_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    main()
