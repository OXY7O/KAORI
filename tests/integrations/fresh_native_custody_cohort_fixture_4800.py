"""Disposable TLS OpenBao bootstrap cohort smoke; never uses actual KAORI provider.

All native root and workload identities exist only in this temporary provider.
Native root retirement and ten role readbacks are actual. The surrounding
fresh installer registration/recovery completion is intentionally synthetic
for the final receipt check, not acceptance of that lifecycle.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from tests.integrations.worker_authority_custody_native_6460 import CONFIG, IMAGE, checked, require, run

TOOL_IMAGE = 'kaori-qa-operator-console-ui:local'


def child(project, cluster, source, image):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
        TransitIssuerBinding,
        qualify_transit_public_key,
    )
    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
    from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_workload_identity as identity
    from scripts import worker_custody_recovery as recovery
    from scripts.devcontainer import fresh_native_custody_bootstrap as cohort

    root = sys.stdin.readline().strip()
    require(bool(root) and not sys.stdin.read(1), 'SYNTHETIC_ROOT_ONLY')
    binding = cohort.FreshCustodyBinding(project, cluster, source, image)
    now = datetime.now(UTC)
    groups = ((False, False), (True, False), (False, True))
    keys, raws, hashes = {}, [], {}
    for runtime, technical in groups:
        purposes = recovery.purposes(runtime, technical)
        for purpose in purposes:
            keys[purpose] = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        public = [keys[p].public_key() for p in purposes]
        plan = recovery.exact_plan(project, cluster, public, runtime=runtime, technical=technical)
        hashes.update({item.purpose: item.public_sha256 for item in plan.purposes})
        raws.append(
            recovery.canonical(
                {
                    'schema': recovery.schema(runtime, technical),
                    'project': project,
                    'cluster': cluster,
                    'source': source,
                    'image': image,
                    'plan_fingerprint': plan.fingerprint,
                    'issued_at': now.isoformat(),
                    'expires_at': (now + timedelta(minutes=15)).isoformat(),
                    **{
                        p + '_public_key': k.public_bytes(
                            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                        ).decode('ascii')
                        for p, k in zip(purposes, public, strict=True)
                    },
                }
            )
        )
    approved = {'fingerprint': None}
    ports = cohort.FreshCustodyReadPorts(
        lambda: binding, lambda: tuple(raws), lambda: datetime.now(UTC), lambda: approved['fingerprint']
    )
    prepared = cohort.prepare_fresh_custody_cohort(binding=binding, ports=ports)
    transport = KV2HTTPTransport(
        endpoint='https://secret-store:8200',
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
            ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
        ),
    )
    try:
        cohort.provision_fresh_custody_cohort(prepared, transport=transport, root=root, ports=ports)
    except ValueError:
        pass
    else:
        raise ValueError('UNAPPROVED_COHORT_ACCEPTED')
    approved['fingerprint'] = prepared.fingerprint
    pending = cohort.provision_fresh_custody_cohort(prepared, transport=transport, root=root, ports=ports)
    require(sum(len(group) for group in pending.pins) == 10, 'NATIVE_COHORT_10_OF_10')
    print('FRESH_NATIVE_COHORT_PROVISION=PASS; 2+2+6 exact native roles; no provider registration', flush=True)
    try:
        cohort.provision_fresh_custody_cohort(prepared, transport=transport, root=root, ports=ports)
    except ValueError:
        print('FRESH_NATIVE_COHORT_REPLAY_REFUSED=PASS', flush=True)
    else:
        raise ValueError('NATIVE_COHORT_REPLAY_ACCEPTED')
    code, _ = transport._request('/v1/auth/token/revoke-self', method='POST', token=root, payload={})
    require(code == 204, 'DISPOSABLE_ROOT_RETIRE')
    code, _ = transport._request('/v1/auth/token/lookup-self', token=root)
    require(code == 403, 'DISPOSABLE_ROOT_RETIRED')
    del root
    print('FRESH_NATIVE_COHORT_ROOT_RETIREMENT=PASS; disposable root denied', flush=True)

    def read_native_pin(purpose):
        key = keys[purpose]
        authority, policy, mount, name = identity.worker_custody_contract(project, purpose)
        token = identity._runtime_login(
            transport, cluster_id=cluster, key=key, authority=authority, role='custodian', policy=policy
        )
        status, body = transport._request(f'/v1/{mount}/keys/{name}', token=token)
        require(status == 200, 'ROLE_PUBLIC_KEY_READBACK')
        metadata = body['data']
        raw = base64.b64decode(metadata['keys']['1']['public_key'], validate=True)
        from hashlib import sha256

        bind = TransitIssuerBinding(
            'openbao', 'https://secret-store:8200', cluster, '', mount, name, 1, sha256(raw).hexdigest()
        )
        require(qualify_transit_public_key(metadata, bind) == raw, 'NONEXPORTABLE_NATIVE_KEY')
        another = next(p for p in keys if p != purpose)
        _, _, other_mount, other_name = identity.worker_custody_contract(project, another)
        denied, _ = transport._request(f'/v1/{other_mount}/keys/{other_name}', token=token)
        require(denied == 403, 'CROSS_ROLE_READ_ISOLATION')
        del token
        return raw.hex()

    for group in pending.pins:
        for purpose, pin in group:
            require(read_native_pin(purpose) == pin, 'NATIVE_INDEPENDENT_ROLE_PIN')
    print(
        'FRESH_NATIVE_COHORT_ROLE_READBACK=PASS; ten independently scoped role tokens, no cross-role read', flush=True
    )
    incomplete = cohort.FreshCustodyRetirement(binding, prepared.fingerprint, True, False, False)
    try:
        cohort.finalize_fresh_custody(
            prepared, pending, read_retirement=lambda: incomplete, read_native_pin=read_native_pin
        )
    except ValueError:
        print('FRESH_NATIVE_COHORT_HANDOFF_WITHOUT_REGISTRATION_REFUSED=PASS', flush=True)
    else:
        raise ValueError('HANDOFF_WITHOUT_FULL_RETIREMENT_ACCEPTED')
    # Surrounding app registration/recovery readback is intentionally a
    # synthetic trusted fixture port. No assertion of actual installer UAT.
    synthetic = cohort.FreshCustodyRetirement(binding, prepared.fingerprint, True, True, True)
    outputs = cohort.finalize_fresh_custody(
        prepared, pending, read_retirement=lambda: synthetic, read_native_pin=read_native_pin
    )
    require(len(outputs) == 3, 'SYNTHETIC_HANDOFF_3')
    print('FRESH_NATIVE_COHORT_HANDOFF=PASS; public receipts only; registration/recovery fixture simulated', flush=True)


def host(*, concrete_job=False, stock_parent=False, host_owner=False):
    tag = uuid4().hex[:16]
    project = 'kaori-dev-fresh-vscode-' + tag
    net = project + '_default' if concrete_job else 'kaori-fresh-custody-qa-' + tag
    source = Path(__file__).resolve().parents[2]
    revision = 'a' * 40  # synthetic native plan identity; not live checkout metadata
    image = (
        checked(['docker', 'image', 'inspect', TOOL_IMAGE, '--format', '{{.Id}}'], 'CACHED_QA_IMAGE').decode().strip()
    )
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None, 'QAI')
    checked(['docker', 'image', 'inspect', IMAGE], 'PINNED_CACHED_BAO')
    provider = None
    with tempfile.TemporaryDirectory(prefix='kaori-fresh-custody-qa-') as tmp:
        tls = Path(tmp)
        tls.chmod(0o755)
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
            'DISPOSABLE_TLS',
        )
        (tls / 'server.key').chmod(0o644)
        (tls / 'server.crt').chmod(0o644)
        checked(
            ['docker', 'network', 'create', '--internal', '--label', 'com.docker.compose.project=' + project, net],
            'INTERNAL_NETWORK',
        )
        try:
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
                        net,
                        '--network-alias',
                        'secret-store',
                        '--label',
                        'com.docker.compose.project=' + project,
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
                        f'type=bind,src={tls},dst=/fixture-tls,readonly',
                        '--entrypoint',
                        '/bin/sh',
                        IMAGE,
                        '-ec',
                        'umask 077; printf "%s" "$1" > /tmp/native.hcl; exec bao server -config=/tmp/native.hcl',
                        'fixture',
                        CONFIG,
                    ],
                    'DISPOSABLE_BAO',
                )
                .decode()
                .strip()
            )
            require(re.fullmatch(r'[a-f0-9]{64}', provider) is not None, 'DISPOSABLE_BAO_ID')

            def bao(args, token='', payload=b''):
                return run(
                    [
                        'docker',
                        'exec',
                        '-i',
                        provider,
                        '/bin/sh',
                        '-ec',
                        'IFS= read -r BAO_TOKEN; export BAO_TOKEN BAO_ADDR=https://secret-store:8200 BAO_CACERT=/fixture-tls/server.crt; unset VAULT_TOKEN VAULT_ADDR BAO_NAMESPACE VAULT_NAMESPACE; exec bao "$@"',
                        'fixture',
                        *args,
                    ],
                    token.encode('ascii') + bytes([10]) + payload,
                )

            deadline = time.monotonic() + 30
            while True:
                status = bao(['status', '-format=json'])
                if status.returncode in (0, 2) and status.stdout:
                    state = json.loads(status.stdout)
                    if state.get('initialized') is False and state.get('sealed') is True:
                        break
                require(time.monotonic() < deadline, 'OPENBAO_START')
                time.sleep(1)
            require(state.get('version') == '2.7.3', 'PINNED_PROVIDER_VERSION')
            initialized = bao(['operator', 'init', '-key-shares=1', '-key-threshold=1', '-format=json'])
            require(initialized.returncode == 0, 'DISPOSABLE_INIT')
            init = json.loads(initialized.stdout)
            result = bao(
                ['write', '-format=json', 'sys/unseal', '-'],
                payload=json.dumps({'key': init['unseal_keys_b64'][0]}).encode(),
            )
            require(result.returncode == 0, 'DISPOSABLE_UNSEAL')
            health = bao(['status', '-format=json'])
            require(health.returncode == 0, 'DISPOSABLE_READY')
            cluster = json.loads(health.stdout)['cluster_id']
            if concrete_job:
                from tests.integrations.fresh_native_custody_job_fixture_4800 import run_job_fixture

                run_job_fixture(
                    project=project,
                    cluster=cluster,
                    revision=revision,
                    image=image,
                    source=source,
                    tls=tls,
                    stock_parent=stock_parent,
                    host_owner=host_owner,
                    net=net,
                    root_token=init['root_token'],
                    bao=bao,
                )
                del init
                return
            cmd = [
                'docker',
                'run',
                '--rm',
                '-i',
                '--pull',
                'never',
                '--read-only',
                '--network',
                net,
                '--user',
                '1000:1000',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--tmpfs',
                '/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777',
                '--mount',
                f'type=bind,src={source},dst=/qa,readonly',
                '--mount',
                f'type=bind,src={tls / "server.crt"},dst=/fixture-ca.crt,readonly',
                '-e',
                'APP_ENV=development',
                '-e',
                'PYTHONDONTWRITEBYTECODE=1',
                '-e',
                'KAORI_LOCAL_RECOVERY_TARGET=' + project,
                '-e',
                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                '-e',
                'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
                '--workdir',
                '/qa',
                '--entrypoint',
                'python',
                TOOL_IMAGE,
                '-B',
                '-m',
                'tests.integrations.fresh_native_custody_cohort_fixture_4800',
                'child',
                project,
                cluster,
                revision,
                image,
            ]
            result = run(cmd, init['root_token'].encode('ascii') + bytes([10]), timeout=300)
            del init
            if result.stdout:
                print(result.stdout.decode('utf-8', errors='replace'), end='')
            require(result.returncode == 0, 'NATIVE_COHORT_FIXTURE_CHILD')
        finally:
            if provider:
                s = subprocess.run(
                    [
                        'docker',
                        'inspect',
                        '--format',
                        '{{index .Config.Labels "com.docker.compose.project"}}',
                        provider,
                    ],
                    capture_output=True,
                )
                if s.returncode == 0 and s.stdout.decode().strip() == project:
                    subprocess.run(['docker', 'stop', provider], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(['docker', 'network', 'rm', net], check=True, stdout=subprocess.DEVNULL)
            if concrete_job:
                print('FRESH_INSTALLER_JOB_PROVIDER_CLEANUP=PASS')
    print('FRESH_NATIVE_COHORT_DISPOSABLE_CLEANUP=PASS')


if __name__ == '__main__':
    if len(sys.argv) == 2 and sys.argv[1] == 'host':
        host()
    elif sys.argv[1:] == ['host-job']:
        host(concrete_job=True)
    elif sys.argv[1:] == ['host-stock']:
        host(concrete_job=True, stock_parent=True)
    elif sys.argv[1:] == ['host-owner-ui']:
        host(concrete_job=True, stock_parent=True, host_owner=True)
    elif len(sys.argv) == 6 and sys.argv[1] == 'child':
        child(*sys.argv[2:])
    else:
        raise SystemExit('Disposable fixture mode only')
