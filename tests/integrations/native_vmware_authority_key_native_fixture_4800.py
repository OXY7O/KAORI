"""Real isolated TLS OpenBao authority bootstrap followed by provider key cohort.

VMware source and approval actor are fixture identities; this tests the actual
native custody operations, not any live independent network authority.
"""

import json
import secrets
import select
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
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
p=json.loads(sys.stdin.buffer.readline(196609))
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
if mode=='enroll-recovery-create':
 from scripts import openbao_native_recovery as recovery
 recovery.enroll(transport,s.cluster,p['root'],p['password'])
 print(json.dumps({'state':'enrolled'}))
 sys.exit(0)
if mode=='five-key-bridge-create':
 from pathlib import Path
 from tempfile import TemporaryDirectory
 from scripts.devcontainer import native_five_key_dispatch_native as native_client
 from scripts.devcontainer import combined_native_setup_host_job as host_job
 from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
 wire_out=sys.stdout.buffer
 def owner_frame(frame):
  wire_out.write(canonical({'frame':frame})+bytes([10]));wire_out.flush()
  while True:
   line=sys.stdin.buffer.readline(196609)
   value=json.loads(line)
   assert canonical(value)+bytes([10])==line
   if set(value)=={'value'}:return value['value']
   assert set(value)=={'native-read'}
   observed=client.read_native_authority_frame(value['native-read'])
   wire_out.write(canonical({'native-value':observed})+bytes([10]));wire_out.flush()
 packet=bytes.fromhex(p['packet'])
 client=native_client.NativeFiveKeyPublicClient(packet=packet,scope=s,owner_pin=owner,offer_fingerprint=p['offer_ref'],lifecycle_ref=p['lifecycle_ref'],read_owner=owner_frame,read_lifecycle_ref=lambda:p['lifecycle_ref'],clock=clock)
 count=[0];original=client.read_current_intent
 def full():
  count[0]+=1
  return original()
 client.read_current_intent=full
 with TemporaryDirectory(prefix='kaori-five-key-bridge-fixture-') as folder:
  directory=Path(folder);pin=directory/'root.pub';pin.write_text(owner.hex()+chr(10));pin.chmod(0o600)
  # This child has no Docker socket and never calls the portable lock
  # functions. Its separately signed host context is verified under pin.
  def forbidden_host(*a):
   raise AssertionError('socketless private native caller touched host Docker')
  host_job._require_host_context=forbidden_host
  host_job._locks=forbidden_host
  if p.get('fixture_recovery'):
   from scripts.devcontainer.native_five_key_dispatch_native import run_private_recovery
   args=dict(client=client,directory=directory,transport=transport,password=p['operator_password'],prepared_shares=tuple(bytes.fromhex(v) for v in p['fixture_shares']))
   receipt=run_private_recovery(**args)
   assert receipt['temporary_authority']=='retired'
   assert receipt['operator_authority']=='retired'
   result=json.loads(bytes.fromhex(receipt['result']))
  else:
   args=dict(directory=directory,transport=transport,root=p['root'])
   result=json.loads(client.execute_private_root(**args))
  assert len(result['provider_keys'])==4 and len({result['authority']['public_key'],*[r['public_key'] for r in result['provider_keys'].values()]})==5
  assert count[0]==9
  try:
   if p.get('fixture_recovery'):run_private_recovery(**args)
   else:client.execute_private_root(**args)
  except ValueError:pass
  else:raise ValueError('bridge replay accepted')
  sys.stdout.buffer.write(canonical({'result':{'provider_keys':4,'full_native_reads':count[0]}})+bytes([10]));sys.stdout.buffer.flush()
elif mode=='five-key-create':
 from dataclasses import asdict
 from pathlib import Path
 from tempfile import TemporaryDirectory
 from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
 from scripts.devcontainer import native_five_key_review as batch
 from scripts.devcontainer import native_five_key_offer as offer
 from scripts.devcontainer import combined_native_setup_host_job as host_job
 # Synthetic source actors and fresh in-memory fixture owner only. Native
 # mutations below go solely to the actual isolated TLS OpenBao fixture.
 fixture_owner=Ed25519PrivateKey.generate();owner=fixture_owner.public_key().public_bytes_raw()
 scope_wire=asdict(s)
 deployment=dict(deployment_ref='a'*64,deployment_evidence_ref='b'*64,source_owner_id=12,checker_id=13,cluster_id=s.cluster,expires_at=expires.isoformat())
 independent=offer.independent_owner_ref(scope_wire,deployment)
 def current_intent():
  return batch.prepare_current_five_key_offer(scope=s,read_scope=lambda:s,read_source=lambda:source,read_deployment=lambda:deployment,read_deployment_owner=lambda:owner,read_assets=lambda:assets,read_binding=binding,clock=clock,issued_at=issued,expires_at=expires)
 prepared=current_intent();intent=prepared.intent;raw=prepared.offer_wire;ref=sha256(raw).hexdigest()
 decision=dict(scope=scope_wire,offer_fingerprint=ref,intent_fingerprint=intent.fingerprint,independent_owner_ref=independent,owner_decision='7'*64,checker_decision='8'*64,**{f:False for f in offer.FLAGS})
 def paired(actual):
  return (raw,decision) if actual==ref else None
 def forbidden(*args):
  raise ValueError('split review read')
 signed=batch.sign_current_five_key_approval(intent,offer_wire=raw,read_current_intent=lambda:current_intent().intent,read_current_offer=forbidden,read_dual_approval=forbidden,read_current_review=paired,read_owner_pin=lambda:owner,sign_owner=fixture_owner.sign,clock=clock)
 count=[0]
 def full():
  count[0]+=1
  return current_intent().intent
 with TemporaryDirectory(prefix='kaori-five-key-fixture-') as folder:
  directory=Path(folder);pin=directory/'root.pub';pin.write_text(owner.hex()+chr(10));pin.chmod(0o600)
  # Host operator lifecycle is a fixture-only boundary, not a claim that
  # the real host/custody has been qualified by this isolated TLS test.
  host_job._require_host_context=lambda *a:directory
  host_job._locks=lambda *a:None
  args=dict(intent=intent,directory=directory,checkout=str(directory),offer_wire=raw,read_current_offer=forbidden,read_dual_approval=forbidden,read_current_review=paired,transport=transport,root=p['root'],read_current_intent=full,read_approval_wire=lambda:signed,read_owner_pin=lambda:owner,read_independent_owner_ref=lambda:independent,require_native_lifecycle=lambda:None,sign_owner_phase=fixture_owner.sign,clock=clock)
  result=json.loads(batch.execute_approved_five_key_batch(**args))
  assert len(result['provider_keys'])==4 and len({result['authority']['public_key'],*[r['public_key'] for r in result['provider_keys'].values()]})==5
  assert all(result[f] is False for f in offer.FLAGS) and count[0]==9
  try:batch.execute_approved_five_key_batch(**args)
  except ValueError:pass
  else:raise ValueError('combined batch replay accepted')
  print(json.dumps(dict(provider_keys=4,full_native_reads=count[0])))
elif mode=='authority-create':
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


def bridged_batch(provider, network, project, image, packet, owner, *, operator_password=None):
    """Separate host signer + network-isolated native child, all identities fixture-only."""
    from cryptography.hazmat.primitives import serialization

    from scripts.devcontainer import managed_issuer_host_controller as issuer
    from scripts.devcontainer import managed_native_five_key_dispatch as managed
    from scripts.devcontainer import native_five_key_dispatch_protocol as protocol
    from scripts.devcontainer import native_five_key_offer as offer
    from scripts.devcontainer import native_five_key_review as batch
    from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
    from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
    from scripts.devcontainer.combined_vmware_network_source import VMwareMember, VMwareSource
    from scripts.devcontainer.native_public_review_primitives import NativeWitnessScope

    s = NativeWitnessScope(**packet['scope'])
    members = tuple(VMwareMember(**m) for m in packet['members'])
    source = VMwareSource('a' * 64, 'b' * 64, 'c' * 64, members)
    assets = tuple(m.asset_id for m in members)

    def clock():
        return datetime.now(UTC)

    issued, expires = (datetime.fromisoformat(packet[k]) for k in ('issued', 'expires'))
    pin = owner.public_key().public_bytes_raw()
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=12,
        checker_id=13,
        cluster_id=s.cluster,
        expires_at=expires.isoformat(),
    )

    def binding(purpose, asset):
        return LocalSourceBinding(
            purpose,
            asset,
            sha256(asset.encode()).hexdigest(),
            'd' * 64,
            resolver_fingerprint='e' * 64 if purpose == 'dns_resolution' else None,
            principal='fixture' if purpose == 'privileged_identity' else None,
            uid=1000 if purpose == 'privileged_identity' else None,
            network_namespace_ref=sha256(('ns' + asset).encode()).hexdigest()
            if purpose == 'network_path_policy'
            else None,
        )

    def derive():
        return batch.prepare_current_five_key_offer(
            scope=s,
            read_scope=lambda: s,
            read_source=lambda: source,
            read_deployment=lambda: deployment,
            read_deployment_owner=lambda: pin,
            read_assets=lambda: assets,
            read_binding=binding,
            clock=clock,
            issued_at=issued,
            expires_at=expires,
        )

    prepared = derive()
    plan = prepared.intent.authority_plan
    ref = sha256(prepared.offer_wire).hexdigest()
    lifecycle = secrets.token_hex(32)
    decision = dict(
        scope=packet['scope'],
        offer_fingerprint=ref,
        intent_fingerprint=prepared.intent.fingerprint,
        independent_owner_ref=plan.independent_owner_ref,
        owner_decision='7' * 64,
        checker_decision='8' * 64,
        **{f: False for f in offer.FLAGS},
    )
    wire = protocol.build_dispatch_packet(prepared, decision, lifecycle_ref=lifecycle, now=clock())

    def current_dispatch():
        return protocol.build_dispatch_packet(derive(), decision, lifecycle_ref=lifecycle, now=clock())

    def actual_network_authority():
        # Read through the fixed private native child while its own root is
        # alive. The host signer never uses the fixture provider root here.
        need(process is not None and process.poll() is None)
        frame = {'native-read': {'op': 'network-authority', 'lifecycle_ref': lifecycle}}
        process.stdin.write(canonical(frame) + bytes([10]))
        process.stdin.flush()
        ready = select.select([process.stdout], [], [], 30)[0]
        need(bool(ready))
        line = process.stdout.readline(16385)
        need(bool(line) and len(line) <= 16384)
        value = json.loads(line)
        need(canonical(value) + bytes([10]) == line and set(value) == {'native-value'})
        row = value['native-value']
        if row is None:
            return None
        need(type(row) is dict and set(row) == {'public_key', 'authority_ref', 'source_fingerprint'})
        native = NetworkPolicyAuthority(
            bytes.fromhex(row['public_key']), row['authority_ref'], row['source_fingerprint']
        )
        need(native.public_payload() == row)
        return native

    process = None

    with tempfile.TemporaryDirectory(prefix='kaori-fixture-host-signer-') as folder:
        directory = Path(folder)
        (directory / 'root.pub').write_text(pin.hex() + chr(10))
        (directory / 'root.pub').chmod(0o600)
        (directory / 'root.key').write_bytes(
            owner.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        (directory / 'root.key').chmod(0o600)
        permit = SimpleNamespace(
            project=s.project,
            cluster_id=s.cluster,
            source_sha=s.source,
            workspace_image=s.image,
            connection_id=s.connection_id,
            expires_at=expires,
            deployment_ref='a' * 64,
            source_owner_id=12,
            checker_id=13,
        )
        runtime = object()
        host = SimpleNamespace(pin=pin, directory=directory, permit=permit, runtime=lambda: runtime)
        with (
            patch.object(issuer, 'read_controller_permit', lambda *a, **kw: permit),
            patch.object(issuer, 'controller_activation_ready', lambda *a, **kw: True),
            managed.open_managed_five_key_dispatch(
                host,
                packet=wire,
                scope=s,
                offer_fingerprint=ref,
                lifecycle_ref=lifecycle,
                read_current_dispatch=current_dispatch,
                read_current_review=lambda actual: (prepared.offer_wire, decision) if actual == ref else None,
                read_native_authority=actual_network_authority,
                read_lifecycle_ref=lambda: lifecycle,
                clock=clock,
            ) as channel,
        ):
            args = [
                'docker',
                'run',
                '--rm',
                '-i',
                '--network',
                network,
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--read-only',
                '--log-driver',
                'none',
                '--user',
                '1000:1000',
                '--tmpfs',
                '/tmp:rw,noexec,nosuid,nodev,size=16m,uid=1000,gid=1000',
                '--mount',
                f'type=bind,source={Path.cwd().resolve()},target={ROOT},readonly',
                '--mount',
                f'type=bind,source={provider.ca},target=/run/kaori/operator-ca.crt,readonly',
                '--workdir',
                str(ROOT),
                '-e',
                'APP_ENV=development',
                '-e',
                'KAORI_LOCAL_RECOVERY_TARGET=' + project,
                '-e',
                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                '-e',
                'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
                '--entrypoint',
                'python',
                image,
                '-B',
                '-c',
                CHILD,
            ]
            process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                intake = dict(
                    packet, mode='five-key-bridge-create', packet=wire.hex(), offer_ref=ref, lifecycle_ref=lifecycle
                )
                if operator_password is not None:
                    intake.update(
                        fixture_recovery=True,
                        operator_password=operator_password,
                        fixture_shares=[v.hex() for v in provider.shares],
                    )
                else:
                    intake['root'] = provider.root
                process.stdin.write(canonical(intake) + bytes([10]))
                process.stdin.flush()
                deadline = time.monotonic() + 240
                while time.monotonic() < deadline:
                    ready = select.select([process.stdout], [], [], max(1, deadline - time.monotonic()))[0]
                    need(bool(ready))
                    line = process.stdout.readline(196609)
                    need(bool(line) and len(line) <= 196608)
                    value = json.loads(line)
                    need(canonical(value) + bytes([10]) == line)
                    if set(value) == {'result'}:
                        need(value['result'] == {'provider_keys': 4, 'full_native_reads': 9})
                        break
                    need(set(value) == {'frame'})
                    response = channel.read_public_frame(value['frame'])
                    process.stdin.write(canonical({'value': response}) + bytes([10]))
                    process.stdin.flush()
                else:
                    raise ValueError('Disposable bridge timed out')
                process.stdin.close()
                need(process.wait(timeout=30) == 0)
                need(len(list(directory.glob('native-five-key-host-*.signature'))) == 2)
                print(
                    'DISPOSABLE_NATIVE_FIVE_KEY_BRIDGE=PASS; separate fixture host signer, actual TLS native writes, public frames only, exact replay refused',
                    flush=True,
                )
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=10)


def main():
    project = 'kaori-dev-fresh-vscode-' + secrets.token_hex(8)
    network = project + '_default'
    netid = docker('network', 'create', '--internal', '--label', LABEL + '=' + project, network)
    recovery_mode = '--five-key-recovery-only' in sys.argv
    provider = DisposableNativeProvider(project, network, quorum=recovery_mode)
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
            if mode == 'five-key-create':
                args += ['--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=16m,uid=1000,gid=1000']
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

        if recovery_mode:
            password = secrets.token_hex(24)
            need(child('enroll-recovery-create', password=password) == {'state': 'enrolled'})
            bridged_batch(provider, network, project, image, packet, owner, operator_password=password)
            print('DISPOSABLE_NATIVE_FIVE_KEY_QUORUM=PASS; isolated recovery and retirement', flush=True)
            return
        if '--five-key-bridge-only' in sys.argv:
            bridged_batch(provider, network, project, image, packet, owner)
            return

        if '--five-key-batch-only' in sys.argv:
            result = child('five-key-create')
            need(result == {'provider_keys': 4, 'full_native_reads': 9})
            print(
                'DISPOSABLE_NATIVE_FIVE_KEY_TLS_BATCH=PASS; actual TLS native writes, 9 full reads, exact replay refused; synthetic owner/lifecycle',
                flush=True,
            )
            return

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
