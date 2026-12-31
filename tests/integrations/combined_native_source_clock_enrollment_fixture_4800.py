"""Actual disposable native clock source identity and separate Transit signing.

Fixture assets and owner selection are NOT live deployment authority. The
guest performs the real native binding read on each request; the isolated
provider issues one signature using a dedicated sign-only credential. Writer
and reader receive only the separate metadata-read token and public receipt.
No X300 provider, host access, or execution is authorized.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from tests.integrations.combined_native_openbao_fixture_4800 import DisposableNativeProvider
from tests.integrations.combined_prepared_roles_native_4800 import docker, require

PURPOSE = 'independent_clock_reference'
ASSETS = ('fixture-a', 'fixture-b', 'fixture-c')
MOUNT = 'fixture-clock-identity'
KEY = 'clock-provider'
TOOL = os.environ.get('KAORI_QA_SOURCE_IMAGE', 'kaori-qa-operator-console-ui:local')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def actual_binding():
    from scripts.devcontainer import combined_linux_native_sources as native

    binding = native.LocalSourceBinding(
        PURPOSE, 'reference', native._machine_fingerprint(), native._implementation_fingerprint()
    )
    native.observe_reference_clock(binding)
    return asdict(binding)


def child(mode):
    import requests

    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
        TransitIssuerBinding,
        decode_transit_signature,
        qualify_transit_public_key,
    )
    from scripts.devcontainer import combined_native_source_identity as identity
    from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
    from scripts.devcontainer.combined_native_witness_producer import NativePublicPin, NativeWitnessScope

    packet = json.loads(sys.stdin.readline())
    require(re.fullmatch(r'kaori-source-clock-fixture-[a-f0-9]{12}', packet['volume']) is not None)
    identity.VOLUME = packet['volume']
    scope = NativeWitnessScope(**packet['scope'])
    require(scope.project.startswith('kaori-dev-fresh-vscode-'))
    owner = bytes.fromhex(packet['owner_pin'])
    catalog = bytes.fromhex(packet['catalog'])
    if mode == 'prepare':
        plan = identity.plan_native_source_generation(
            scope=scope,
            read_scope=lambda: scope,
            read_owner_key=lambda: owner,
            read_catalog=lambda: catalog,
            read_expected_fingerprint=lambda: packet['catalog_fingerprint'],
            clock=lambda: datetime.now(UTC),
            excluded_keys=(),
        )
        require(tuple(p for p, _ in plan.writer_mounts) == (PURPOSE,))
        for purpose in identity.PURPOSES:
            (Path('/fixture') / identity._subpath(scope, purpose, plan.catalog_fingerprint)).mkdir(
                parents=True, mode=0o755
            )
        print(
            json.dumps({'reader_mounts': plan.reader_mounts, 'writer_mount': dict(plan.writer_mounts)[PURPOSE]}),
            flush=True,
        )
        return

    expectation = identity.bind_native_source_expectation_catalog(
        scope=scope,
        read_scope=lambda: scope,
        read_owner_key=lambda: owner,
        read_catalog=lambda: catalog,
        read_expected_fingerprint=lambda: packet['catalog_fingerprint'],
        clock=lambda: datetime.now(UTC),
        excluded_keys=(),
    )
    source = expectation(PURPOSE).source
    require(source is not None)
    transit = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        scope.cluster,
        '',
        MOUNT,
        KEY,
        1,
        sha256(source.pin.public_key).hexdigest(),
    )

    def metadata(role):
        if role != 'provider:' + PURPOSE:
            return None  # independently enumerated absence in this exact fixture
        reply = requests.get(
            f'https://secret-store:8200/v1/{MOUNT}/keys/{KEY}',
            headers={'X-Vault-Token': packet['pin_token']},
            verify='/fixture-tls/server.crt',
            timeout=10,
        )
        require(reply.status_code == 200)
        raw = qualify_transit_public_key(reply.json()['data'], transit)
        require(raw == source.pin.public_key)
        authority_ref = sha256(
            canonical({'cluster': scope.cluster, 'mount': MOUNT, 'key': KEY, 'version': 1})
        ).hexdigest()
        return NativePublicPin(raw, authority_ref)

    def binding(asset):
        require(asset == 'reference')
        print('READ_BINDING', flush=True)
        return LocalSourceBinding(**json.loads(sys.stdin.readline()))

    def sign(statement):
        reply = requests.post(
            f'https://secret-store:8200/v1/{MOUNT}/sign/{KEY}',
            headers={'X-Vault-Token': packet['sign_token']},
            verify='/fixture-tls/server.crt',
            json={'input': base64.b64encode(statement).decode('ascii'), 'key_version': 1},
            timeout=10,
        )
        require(reply.status_code == 200)
        raw = decode_transit_signature(reply.json()['data']['signature'], key_version=1)
        require(raw is not None)
        return raw

    ports = dict(
        scope=scope,
        read_scope=lambda: scope,
        read_expectation=expectation,
        read_native_pin=metadata,
        clock=lambda: datetime.now(UTC),
        excluded_keys=(bytes.fromhex(packet['owner_pin']),),
    )
    if mode == 'issue':
        now = datetime.now(UTC)
        wire = identity.issue_native_source_identity(
            purpose=PURPOSE,
            assets=ASSETS,
            read_binding=binding,
            sign=sign,
            issued_at=now,
            expires_at=now + timedelta(minutes=5),
            **ports,
        )
        print(json.dumps({'wire': wire.hex()}), flush=True)
    elif mode == 'renew':

        def owner_sign(statement):
            print('SIGN_OWNER_CATALOG:' + statement.hex(), flush=True)
            return bytes.fromhex(sys.stdin.readline().strip())

        refreshed = identity.renew_native_source_catalog(
            scope=scope,
            read_scope=lambda: scope,
            read_owner_key=lambda: owner,
            read_catalog=lambda: catalog,
            read_expected_fingerprint=lambda: packet['catalog_fingerprint'],
            read_native_pin=metadata,
            clock=lambda: datetime.now(UTC),
            expires_at=datetime.fromisoformat(packet['next_expires']),
            sign_owner=owner_sign,
            excluded_keys=(),
        )
        print(json.dumps({'catalog': refreshed.hex()}), flush=True)
    elif mode in ('publish-refuse', 'read-refuse'):
        from app.infrastructure_automation.source import AutomationPilotDenied

        try:
            if mode == 'publish-refuse':
                identity.publish_native_source_identity(bytes.fromhex(packet['wire']), purpose=PURPOSE, **ports)
            else:
                identity.bind_native_provider_source_reader(**ports)(PURPOSE)
        except AutomationPilotDenied:
            print('CLOCK_SOURCE_OLD_GENERATION_REFUSAL=PASS', flush=True)
        else:
            raise ValueError('Old generation accepted')
    elif mode == 'publish':
        wire = bytes.fromhex(packet['wire'])
        require(identity.publish_native_source_identity(wire, purpose=PURPOSE, **ports) == 'published')
        print('CLOCK_SOURCE_RECEIPT_PUBLICATION=PASS', flush=True)
    elif mode == 'read':
        read = identity.bind_native_provider_source_reader(**ports)
        require(read(PURPOSE) == source and all(read(p) is None for p in identity.PURPOSES - {PURPOSE}))
        print(
            'CLOCK_SOURCE_IDENTITY_READBACK=PASS; 1 real disposable identity; 3 explicitly unavailable; no execution',
            flush=True,
        )
    else:
        raise ValueError('Unknown fixture mode')


def host():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    tool_image = docker('image', 'inspect', '--format', '{{.Id}}', TOOL)
    require(re.fullmatch(r'sha256:[0-9a-f]{64}', tool_image) is not None)
    nonce = uuid4().hex
    project, volume = 'kaori-dev-fresh-vscode-' + nonce[:16], 'kaori-source-clock-fixture-' + nonce[:12]
    network = project + '_default'
    repo = Path(__file__).resolve().parents[2]
    binding = actual_binding()
    source_fingerprint = sha256(
        canonical(
            {
                'schema': 'kaori.linux-native-provider-source.v1',
                'purpose': PURPOSE,
                'assets': list(ASSETS),
                'native_identities': {'reference': binding},
            }
        )
    ).hexdigest()
    owner = Ed25519PrivateKey.generate()
    provider = DisposableNativeProvider(project, network)
    docker('network', 'create', '--internal', network)
    docker('volume', 'create', volume)
    try:
        provider.start()
        root = provider.root

        def bao(args, payload=b''):
            result = provider.bao(args, token=root, payload=payload)
            require(result.returncode == 0)
            return result.stdout

        bao(['secrets', 'enable', '-path=' + MOUNT, 'transit'])
        bao(
            [
                'write',
                '-format=json',
                MOUNT + '/keys/' + KEY,
                'type=ed25519',
                'exportable=false',
                'allow_plaintext_backup=false',
            ]
        )
        raw = json.loads(bao(['read', '-format=json', MOUNT + '/keys/' + KEY]))['data']
        pin = base64.b64decode(raw['keys']['1']['public_key'], validate=True)
        require(len(pin) == 32)
        for name, path, cap in [('fixture-pin', 'keys', 'read'), ('fixture-sign', 'sign', 'update')]:
            policy = f'path "{MOUNT}/{path}/{KEY}" {{ capabilities = ["{cap}"] }}'.encode()
            bao(['policy', 'write', name, '-'], policy)

        def token(name):
            return json.loads(
                bao(
                    [
                        'token',
                        'create',
                        '-format=json',
                        '-orphan',
                        '-no-default-policy',
                        '-policy=' + name,
                        '-ttl=10m',
                        '-explicit-max-ttl=10m',
                    ]
                )
            )['auth']['client_token']

        pin_token, sign_token = token('fixture-pin'), token('fixture-sign')
        scope = dict(
            project=project,
            cluster=provider.cluster,
            source=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip(),
            image=provider.image,
            connection_id=1,
            source_review_fingerprint='1' * 64,
            ee_digest='sha256:' + '2' * 64,
        )
        packet = {'scope': scope, 'volume': volume}
        selection = {
            'state': 'registered',
            'source_fingerprint': source_fingerprint,
            'public_key': pin.hex(),
            'authority_ref': sha256(
                canonical({'cluster': provider.cluster, 'mount': MOUNT, 'key': KEY, 'version': 1})
            ).hexdigest(),
        }

        def run(mode, data, mounts=()):
            cmd = [
                'docker',
                'run',
                '--rm',
                '-i',
                '--pull',
                'never',
                '--network',
                'none' if mode == 'prepare' else network,
                '--user',
                '0:0',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--mount',
                f'type=bind,source={repo},target=/workspace/kaori,readonly',
                '--mount',
                f'type=bind,source={provider.ca},target=/fixture-tls/server.crt,readonly',
                '--workdir',
                '/workspace/kaori',
            ]
            for mount in mounts:
                cmd += ['--mount', mount]
            cmd += ['--entrypoint', 'python', tool_image, '-m', __name__, 'child', mode]
            # __name__ is __main__ for CLI, use the exact module path.
            cmd[-3] = 'tests.integrations.combined_native_source_clock_enrollment_fixture_4800'
            proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, stderr=subprocess.DEVNULL
            )
            try:
                proc.stdin.write(json.dumps(data) + '\n')
                proc.stdin.flush()
                lines = []
                for line in proc.stdout:
                    if line.strip() == 'READ_BINDING':
                        proc.stdin.write(json.dumps(actual_binding()) + '\n')
                        proc.stdin.flush()
                    elif line.startswith('SIGN_OWNER_CATALOG:'):
                        require(mode == 'renew')
                        statement = bytes.fromhex(line.strip().split(':', 1)[1])
                        successor = json.loads(statement)
                        predecessor = json.loads(bytes.fromhex(data['catalog']))['payload']
                        require(canonical(successor) == statement)
                        require(
                            {k: v for k, v in successor.items() if k not in ('issued_at', 'expires_at')}
                            == {k: v for k, v in predecessor.items() if k not in ('issued_at', 'expires_at')}
                        )
                        require(successor['expires_at'] == data['next_expires'])
                        require(
                            datetime.fromisoformat(predecessor['issued_at'])
                            <= datetime.fromisoformat(successor['issued_at'])
                            < datetime.fromisoformat(predecessor['expires_at'])
                            < datetime.fromisoformat(successor['expires_at'])
                        )
                        proc.stdin.write(owner.sign(statement).hex() + '\n')
                        proc.stdin.flush()
                    else:
                        lines.append(line.strip())
                require(proc.wait(timeout=30) == 0)
                require(len(lines) == 1)
                return lines[0]
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)

        now = datetime.now(UTC)
        payload = {
            'schema': 'kaori.automation.combined_native_source_catalog.v1',
            'scope': scope,
            'sources': {
                p: selection if p == PURPOSE else {'state': 'unavailable'}
                for p in ('dns_resolution', 'network_path_policy', 'privileged_identity', PURPOSE)
            },
            'issued_at': now.isoformat(),
            'expires_at': (now + timedelta(minutes=10)).isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
        catalog = canonical({'payload': payload, 'signature': owner.sign(canonical(payload)).hex()})
        packet.update(
            owner_pin=owner.public_key().public_bytes_raw().hex(),
            catalog=catalog.hex(),
            catalog_fingerprint=sha256(catalog).hexdigest(),
            pin_token=pin_token,
        )
        mounts = json.loads(
            run(
                'prepare',
                {
                    'scope': scope,
                    'volume': volume,
                    'catalog_fingerprint': packet['catalog_fingerprint'],
                    'owner_pin': packet['owner_pin'],
                    'catalog': packet['catalog'],
                },
                (f'type=volume,source={volume},target=/fixture,volume-nocopy',),
            )
        )
        packet['wire'] = json.loads(run('issue', {**packet, 'sign_token': sign_token}))['wire']
        print('CLOCK_SOURCE_NATIVE_TRANSIT_ISSUANCE=PASS', flush=True)
        print(run('publish', packet, (mounts['writer_mount'],)), flush=True)
        print(run('read', packet, mounts['reader_mounts']), flush=True)
        # Renewal is isolated from the active record; owner signature is
        # obtained from the exact existing fixture owner, never the source key.
        successor = json.loads(
            run('renew', {**packet, 'next_expires': (now + timedelta(minutes=20)).isoformat()}, mounts['reader_mounts'])
        )['catalog']
        successor_wire = bytes.fromhex(successor)
        successor_packet = {**packet, 'catalog': successor, 'catalog_fingerprint': sha256(successor_wire).hexdigest()}
        require(successor_packet['catalog_fingerprint'] != packet['catalog_fingerprint'])
        next_mounts = json.loads(
            run(
                'prepare',
                {
                    'scope': scope,
                    'volume': volume,
                    'catalog_fingerprint': successor_packet['catalog_fingerprint'],
                    'owner_pin': successor_packet['owner_pin'],
                    'catalog': successor_packet['catalog'],
                },
                (f'type=volume,source={volume},target=/fixture,volume-nocopy',),
            )
        )
        require(next_mounts != mounts)
        print(run('publish-refuse', successor_packet, (next_mounts['writer_mount'],)), flush=True)
        print(run('read-refuse', successor_packet, mounts['reader_mounts']), flush=True)
        successor_packet['wire'] = json.loads(run('issue', {**successor_packet, 'sign_token': sign_token}))['wire']
        print(run('publish', successor_packet, (next_mounts['writer_mount'],)), flush=True)
        print(run('read', successor_packet, next_mounts['reader_mounts']), flush=True)
        print(run('read', packet, mounts['reader_mounts']), flush=True)
        print(
            'CLOCK_SOURCE_SAME_SCOPE_RENEWAL=PASS; old and new immutable generations; same owner and source key; no execution',
            flush=True,
        )
    finally:
        provider.close()
        docker('volume', 'rm', volume)
        docker('network', 'rm', network)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'child':
        child(sys.argv[2])
    elif len(sys.argv) == 1:
        host()
    else:
        raise SystemExit(2)
