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
import tempfile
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
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer import combined_native_source_identity as identity
    from scripts.devcontainer import combined_native_source_owner_job as owner_job
    from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
    from scripts.devcontainer.combined_native_witness_producer import NativePublicPin, NativeWitnessScope

    packet = json.loads(sys.stdin.readline())
    require(re.fullmatch(r'kaori-source-clock-fixture-[a-f0-9]{12}', packet['volume']) is not None)
    identity.VOLUME = packet['volume']
    owner_job.VOLUME = packet['volume']
    active.VOLUME = packet['volume']
    scope = NativeWitnessScope(**packet['scope'])
    require(scope.project.startswith('kaori-dev-fresh-vscode-'))
    if mode == 'prepare-active':
        (Path('/fixture') / active._subpath(scope)).mkdir(parents=True, mode=0o755)
        print(json.dumps(active.active_source_selection_mount(scope, 'reader')), flush=True)
        return
    if mode == 'prepare-package-dirs':
        for value in packet['paths']:
            require(type(value) is str and value.startswith(scope.project + '/combined-independent-witness/'))
            path = Path('/fixture') / value
            require(path.resolve().is_relative_to(Path('/fixture') / scope.project))
            path.mkdir(parents=True, mode=0o755, exist_ok=True)
        print('MANAGED_SOURCE_PACKAGE_DIRS=PASS', flush=True)
        return
    if mode == 'read-active':
        selected = active.read_active_source_selection(scope=scope, read_scope=lambda: scope)
        print(json.dumps(None if selected is None else selected.catalog_fingerprint), flush=True)
        return

    def active_fingerprint():
        selected = active.read_active_source_selection(scope=scope, read_scope=lambda: scope)
        return None if selected is None else selected.catalog_fingerprint

    owner = bytes.fromhex(packet['owner_pin'])
    catalog = bytes.fromhex(packet['catalog'])
    if mode in ('prepare-job', 'prepare-initial-job'):
        digest = packet['catalog_fingerprint']
        if mode == 'prepare-initial-job':
            key = owner_job.initial_enrollment_job_fingerprint(scope, digest)
        else:
            key = digest

        def mount(role):
            if mode == 'prepare-initial-job':
                return owner_job.initial_enrollment_job_mount(scope, digest, role)
            return owner_job.owner_job_mount(scope, digest, role)

        (Path('/fixture') / owner_job._subpath(scope, key)).mkdir(parents=True, mode=0o755)
        print(json.dumps({'writer': mount('writer'), 'reader': mount('reader')}), flush=True)
        return
    if mode in ('initial', 'initial-recover'):
        args = dict(
            scope=scope,
            read_scope=lambda: scope,
            read_owner_key=lambda: owner,
            read_catalog=lambda: catalog,
            read_expected_fingerprint=lambda: packet['catalog_fingerprint'],
            clock=lambda: datetime.now(UTC),
            excluded_keys=(),
            read_enrollment_approval=lambda: packet['initial_approval'],
            read_active_catalog_fingerprint=active_fingerprint,
        )
        action = (
            owner_job.prepare_managed_source_enrollment
            if mode == 'initial'
            else owner_job.read_prepared_managed_source_enrollment
        )
        result = action(**args)
        require(result.catalog_fingerprint == packet['catalog_fingerprint'] and result.execution_authorized is False)
        print('CLOCK_SOURCE_INITIAL_OWNER_JOB=PASS; approved catalog; no source signature or execution', flush=True)
        return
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

    if mode == 'metadata-service':
        print('READY', flush=True)
        for line in sys.stdin:
            role = line.strip()
            if role == 'STOP':
                return
            require(role.startswith('provider:') and role.split(':', 1)[1] in identity.PURPOSES)
            pin = metadata(role)
            print(
                json.dumps(
                    None if pin is None else {'public_key': pin.public_key.hex(), 'authority_ref': pin.authority_ref}
                ),
                flush=True,
            )
        return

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

    if mode in (
        'prepare-package',
        'publish-package',
        'read-package',
        'publish-status',
        'activate-package',
        'select-package',
        'read-installed-package',
    ):
        from tests.integrations.combined_native_managed_setup_fixture_4800 import package_phase

        return package_phase(mode, packet, scope, metadata, active_fingerprint, expectation)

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
            expires_at=now + timedelta(minutes=15 if packet.get('managed_fixture') else 5),
            **ports,
        )
        print(json.dumps({'wire': wire.hex()}), flush=True)
    elif mode in ('renew-managed', 'renew-managed-recover'):

        def owner_sign(statement):
            print('SIGN_OWNER_CATALOG:' + statement.hex(), flush=True)
            return bytes.fromhex(sys.stdin.readline().strip())

        args = dict(
            scope=scope,
            read_scope=lambda: scope,
            read_owner_key=lambda: owner,
            read_catalog=lambda: catalog,
            read_expected_fingerprint=lambda: packet['catalog_fingerprint'],
            read_native_pin=metadata,
            clock=lambda: datetime.now(UTC),
            expires_at=datetime.fromisoformat(packet['next_expires']),
            excluded_keys=(),
            read_renewal_approval=lambda: packet['renewal_approval'],
        )
        if mode == 'renew-managed':
            result = owner_job.prepare_managed_source_renewal(**args, sign_owner=owner_sign)
        else:
            result = owner_job.read_prepared_managed_source_renewal(**args)
        require(result.execution_authorized is False)
        print(json.dumps({'catalog': result.wire.hex(), 'recovered': mode == 'renew-managed-recover'}), flush=True)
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


def host(*, managed=False, stock_job=False, stock_renewal=False):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

    from scripts.devcontainer import combined_native_source_host_signer as owner_signer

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
    owner_home = tempfile.TemporaryDirectory(prefix='kaori-fixture-source-owner-')
    fixture_home = Path(owner_home.name)
    fixture_identity = nonce[:16] + '0' * 48
    signer_parent = fixture_home / '.kaori-deployment-signers'
    signer_parent.mkdir(mode=0o700)
    signer_dir = signer_parent / fixture_identity
    signer_dir.mkdir(mode=0o700)
    (signer_dir / 'root.key').write_bytes(owner.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    (signer_dir / 'root.pub').write_text(owner.public_key().public_bytes_raw().hex(), encoding='ascii')
    for name in ('root.key', 'root.pub'):
        (signer_dir / name).chmod(0o600)
    provider = DisposableNativeProvider(project, network)
    docker('network', 'create', '--internal', network)
    docker('volume', 'create', volume)
    custody_proc = None
    custody_name = None
    custody_error = None
    metadata_proc = None
    metadata_name = None
    metadata_error = None
    role_children = {}
    role_plan = {}

    def stop_exact_child(name, proc):
        if proc.poll() is not None:
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=8)
            return
        except subprocess.TimeoutExpired:
            pass
        row = subprocess.run(['docker', 'inspect', name], capture_output=True, check=False, timeout=10)
        if row.returncode == 0:
            values = json.loads(row.stdout)
            require(len(values) == 1 and values[0]['Name'] == '/' + name)
            require(values[0]['Config']['Labels']['org.kaori.fixture.source-clock'] == nonce)
            cid = values[0]['Id']
            require(re.fullmatch(r'[a-f0-9]{64}', cid) is not None)
            docker('rm', '-f', cid)
        proc.wait(timeout=20)

    def failure_hint(stream):
        if stream is None:
            return
        stream.seek(0)
        rows = stream.read().splitlines()
        # Report only traceback frame location and exception class, never
        # command arguments, native token, public/private proof bytes.
        frames = [line.strip() for line in rows if line.lstrip().startswith('File ')]
        if frames:
            print('FIXTURE_REFUSAL_FRAME=' + frames[-1][:200], flush=True)
        if rows and re.fullmatch(r'[A-Za-z_.]+(?:Error|Denied|Refused)(?::.*)?', rows[-1]):
            print('FIXTURE_REFUSAL_CLASS=' + rows[-1].split(':', 1)[0][:100], flush=True)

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
                        '-ttl=25m' if managed else '-ttl=10m',
                        '-explicit-max-ttl=25m' if managed else '-explicit-max-ttl=10m',
                    ]
                )
            )['auth']['client_token']

        pin_token, sign_token = token('fixture-pin'), token('fixture-sign')
        scope = dict(
            project=project,
            cluster=provider.cluster,
            source=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip(),
            image=tool_image if stock_job else provider.image,
            connection_id=1,
            source_review_fingerprint='1' * 64,
            ee_digest='sha256:' + '2' * 64,
        )
        packet = {'scope': scope, 'volume': volume, 'managed_fixture': managed}
        # Fixture-only paths; stock signer still checks exact host custody,
        # native request, owner approval, actual OpenSSL and durable host journal.
        owner_signer._home = lambda: fixture_home
        owner_signer._portable_identity = lambda: (fixture_identity, scope['source'])
        selection = {
            'state': 'registered',
            'source_fingerprint': source_fingerprint,
            'public_key': pin.hex(),
            'authority_ref': sha256(
                canonical({'cluster': provider.cluster, 'mount': MOUNT, 'key': KEY, 'version': 1})
            ).hexdigest(),
        }

        def audit_size():
            # Disposable provider only; never read or print audit records.
            result = subprocess.run(
                ['docker', 'exec', provider.cid, 'wc', '-c', '/openbao/audit/audit.jsonl'],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if result.returncode == 0:
                size = result.stdout.strip().split()[0]
                if size.isdigit():
                    print('FIXTURE_PROVIDER_AUDIT_BYTES=' + size, flush=True)

        def read_roles():
            observed = {}
            for role, cid in role_children.items():
                row = json.loads(docker('inspect', cid))[0]
                require(row['State']['Running'] is True and row['Id'] == cid)
                configs = row['HostConfig'].get('Mounts') or []
                actual = row.get('Mounts') or []
                expected = role_plan[role]
                require(len(configs) == len(actual) == len(expected))
                for wire in expected:
                    parts = dict(field.split('=', 1) if '=' in field else (field, True) for field in wire.split(','))
                    declared = [m for m in configs if m['Target'] == parts['target']]
                    mounted = [m for m in actual if m['Destination'] == parts['target']]
                    require(len(declared) == len(mounted) == 1)
                    declared, mounted = declared[0], mounted[0]
                    require(declared['Type'] == mounted['Type'] == 'volume')
                    require(declared['Source'] == mounted['Name'] == volume)
                    require(declared.get('ReadOnly', False) == ('readonly' in parts))
                    require(mounted['RW'] == ('readonly' not in parts))
                    require(
                        declared['VolumeOptions']['Subpath'] == parts['volume-subpath']
                        and declared['VolumeOptions']['NoCopy'] is True
                    )
                observed[role] = expected
            require(set(observed) == set(role_plan))
            return observed

        def run(mode, data, mounts=(), *, user='0:0'):
            child_name = 'kaori-source-fixture-' + nonce[:12] + '-' + uuid4().hex[:8]
            cmd = [
                'docker',
                'run',
                '--rm',
                '-i',
                '--name',
                child_name,
                '--label',
                'org.kaori.fixture.source-clock=' + nonce,
                '--log-driver',
                'none',
                '--pull',
                'never',
                '--network',
                'none'
                if mode
                in (
                    'prepare',
                    'prepare-job',
                    'prepare-initial-job',
                    'initial',
                    'initial-recover',
                    'prepare-active',
                    'read-active',
                    'prepare-package-dirs',
                )
                else network,
                '--user',
                user,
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
            error = tempfile.TemporaryFile(mode='w+t')
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, stderr=error)
            try:
                proc.stdin.write(json.dumps(data) + '\n')
                proc.stdin.flush()
                lines = []
                owner_signs = 0
                for line in proc.stdout:
                    if line.strip() == 'READ_BINDING':
                        proc.stdin.write(json.dumps(actual_binding()) + '\n')
                        proc.stdin.flush()
                    elif line.startswith('READ_CUSTODY_PIN:'):
                        require(managed and custody_proc is not None)
                        role = line.strip().split(':', 1)[1]
                        custody_proc.stdin.write(role + '\n')
                        custody_proc.stdin.flush()
                        response = custody_proc.stdout.readline()
                        if not response:
                            print('FIXTURE_CUSTODY_PIN_REFUSED=' + role, flush=True)
                            failure_hint(custody_error)
                            audit_size()
                        require(bool(response) and len(response) <= 512)
                        proc.stdin.write(response)
                        proc.stdin.flush()
                    elif line.strip() == 'READ_ROLE_MOUNTS':
                        require(managed)
                        proc.stdin.write(json.dumps(read_roles()) + '\n')
                        proc.stdin.flush()
                    elif line.startswith('SIGN_OWNER_CATALOG:'):
                        require(mode == 'renew-managed')
                        owner_signs += 1
                        statement = bytes.fromhex(line.strip().split(':', 1)[1])
                        signature = owner_signer.sign_catalog_renewal(
                            statement,
                            read_scope=lambda: scope,
                            read_owner_key=lambda: owner.public_key().public_bytes_raw(),
                            read_catalog=lambda: bytes.fromhex(packet['catalog']),
                            read_active_fingerprint=lambda: packet['catalog_fingerprint'],
                            read_renewal_approval=lambda: renewal_approval,
                            clock=lambda: datetime.now(UTC),
                            expires_at=datetime.fromisoformat(data['next_expires']),
                        )
                        proc.stdin.write(signature.hex() + '\n')
                        proc.stdin.flush()
                    else:
                        lines.append(line.strip())
                exit_code = proc.wait(timeout=30)
                if exit_code:
                    print('FIXTURE_PHASE_REFUSED=' + mode, flush=True)
                    failure_hint(error)
                require(exit_code == 0)
                require(len(lines) == 1)
                if mode == 'renew-managed':
                    require(owner_signs == 1)
                elif mode == 'renew-managed-recover':
                    require(owner_signs == 0)
                return lines[0]
            finally:
                stop_exact_child(child_name, proc)
                error.close()

        now = datetime.now(UTC)
        payload = {
            'schema': 'kaori.automation.combined_native_source_catalog.v1',
            'scope': scope,
            'sources': {
                p: selection if p == PURPOSE else {'state': 'unavailable'}
                for p in ('dns_resolution', 'network_path_policy', 'privileged_identity', PURPOSE)
            },
            'issued_at': now.isoformat(),
            'expires_at': (now + timedelta(minutes=20 if managed else 10)).isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
        active_mount = json.loads(
            run('prepare-active', packet, (f'type=volume,source={volume},target=/fixture,volume-nocopy',))
        )

        def read_active():
            return json.loads(run('read-active', packet, (active_mount,)))

        owner_ports = dict(
            read_scope=lambda: scope,
            read_owner_key=lambda: owner.public_key().public_bytes_raw(),
            read_sources=lambda: payload['sources'],
            read_active_fingerprint=read_active,
            clock=lambda: datetime.now(UTC),
            issued_at=now,
            expires_at=now + timedelta(minutes=20 if managed else 10),
        )
        owner_review = owner_signer.prepare_initial_source_catalog_review(**owner_ports)
        catalog = owner_signer.issue_initial_source_catalog(
            owner_review, **owner_ports, read_approval=lambda: owner_review.fingerprint
        )
        require(json.loads(catalog)['payload'] == payload)
        print(
            'CLOCK_SOURCE_INITIAL_HOST_CATALOG=PASS; exact fixture approval; real host signer and protected active absence',
            flush=True,
        )
        packet.update(
            owner_pin=owner.public_key().public_bytes_raw().hex(),
            catalog=catalog.hex(),
            catalog_fingerprint=sha256(catalog).hexdigest(),
            pin_token=pin_token,
        )
        initial_packet = {k: packet[k] for k in ('scope', 'volume', 'catalog_fingerprint', 'owner_pin', 'catalog')}
        initial_packet['initial_approval'] = packet['catalog_fingerprint']
        initial_mounts = json.loads(
            run('prepare-initial-job', initial_packet, (f'type=volume,source={volume},target=/fixture,volume-nocopy',))
        )
        print(run('initial', initial_packet, (initial_mounts['writer'], active_mount)), flush=True)
        print(run('initial-recover', initial_packet, (initial_mounts['reader'], active_mount)), flush=True)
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
        if managed:
            # Real separate native custody fixture. Only public pin/receipt
            # readbacks cross the private pipe; the role keys remain in it.
            custody_name = 'kaori-source-fixture-' + nonce[:12] + '-custody'
            custody_cmd = [
                'docker',
                'run',
                '--rm',
                '-i',
                '--name',
                custody_name,
                '--label',
                'org.kaori.fixture.source-clock=' + nonce,
                '--pull',
                'never',
                '--network',
                network,
                '--user',
                '0:0',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--log-driver',
                'none',
                '--mount',
                f'type=bind,source={repo},target=/workspace/kaori,readonly',
                '--mount',
                f'type=bind,source={provider.ca},target=/fixture-tls/server.crt,readonly',
                '-e',
                'APP_ENV=development',
                '-e',
                'KAORI_LOCAL_RECOVERY_TARGET=' + project,
                '-e',
                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                '-e',
                'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-tls/server.crt',
                '--workdir',
                '/workspace/kaori',
                '--entrypoint',
                'python',
                tool_image,
                '-B',
                '-m',
                'tests.integrations.combined_native_managed_setup_fixture_4800',
                'custody',
            ]
            custody_error = tempfile.TemporaryFile(mode='w+t')
            custody_proc = subprocess.Popen(
                custody_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, stderr=custody_error
            )
            custody_proc.stdin.write(json.dumps({'scope': scope, 'root': root}) + '\n')
            custody_proc.stdin.flush()
            raw_custody = custody_proc.stdout.readline()
            if not raw_custody:
                failure_hint(custody_error)
            require(bool(raw_custody) and len(raw_custody) <= 65536)
            custody = json.loads(raw_custody)
            require(len(custody['pins']) == 6 and len(custody['prior_roots']) == 4)
            require(provider.bao(['token', 'lookup-self'], token=root).returncode != 0)
            print('MANAGED_SOURCE_CUSTODY=PASS; actual 4 prior + 6 technical role pins; root retired', flush=True)
            package_now = datetime.now(UTC)
            source_expires = datetime.fromisoformat(json.loads(bytes.fromhex(packet['wire']))['payload']['expires_at'])
            packet.update(
                custody=custody,
                package_issued=package_now.isoformat(),
                package_expires=min(source_expires, datetime.fromisoformat(payload['expires_at'])).isoformat(),
            )
            if stock_job:
                from scripts.devcontainer import combined_native_setup_host_job as stock
                from scripts.devcontainer import combined_native_setup_launch as stock_plan
                from scripts.devcontainer.portable_technical_witness_install import (
                    CompletedTechnicalCustody,
                    PriorCustody,
                    TechnicalCustodyPreflight,
                )

                # Fixture-only protected host binding. Actual stock launch,
                # networkless native job, public readback protocol, and real
                # native metadata processes are unchanged.
                prior = PriorCustody(tuple(custody['prior_workloads']), tuple(custody['prior_roots']))
                snapshot = CompletedTechnicalCustody(
                    custody['origin'],
                    bytes.fromhex(custody['intake']),
                    bytes.fromhex(custody['proof']),
                    prior,
                    tuple(tuple(row) for row in custody['pins']),
                )
                baseline = TechnicalCustodyPreflight('qualified', prior, snapshot)
                stock.PARENT = fixture_home
                stock.VOLUME = stock_plan.VOLUME = volume

                def fixture_context(actual_scope, checkout):
                    require(actual_scope == scope and checkout == str(repo))
                    return fixture_home

                stock._require_host_context = fixture_context
                stock._locks = lambda state: require(state == fixture_home)
                stock.read_technical_custody_preflight = lambda *a: baseline
                stock.recheck_qualified_technical_custody = lambda *a: baseline
                original_command = stock.native_setup_phase_command

                def fixture_command(request, *, checkout, nonce):
                    command = original_command(request, checkout=checkout, nonce=nonce)
                    require(command[-1] == 'scripts.devcontainer.combined_native_setup_job')
                    command[-4:-4] = [
                        '--mount',
                        f'type=bind,source={repo}/tests,target=/workspace/kaori/tests,readonly',
                    ]
                    command[-1] = 'tests.integrations.combined_native_managed_setup_fixture_4800'
                    command += ['stock-native', volume]
                    return command

                stock.native_setup_phase_command = fixture_command

                metadata_name = 'kaori-source-fixture-' + nonce[:12] + '-metadata'
                metadata_cmd = [
                    'docker',
                    'run',
                    '--rm',
                    '-i',
                    '--name',
                    metadata_name,
                    '--label',
                    'org.kaori.fixture.source-clock=' + nonce,
                    '--pull',
                    'never',
                    '--network',
                    network,
                    '--user',
                    '1000:1000',
                    '--cap-drop',
                    'ALL',
                    '--security-opt',
                    'no-new-privileges:true',
                    '--log-driver',
                    'none',
                    '--mount',
                    f'type=bind,source={repo},target=/workspace/kaori,readonly',
                    '--mount',
                    f'type=bind,source={provider.ca},target=/fixture-tls/server.crt,readonly',
                    '--workdir',
                    '/workspace/kaori',
                    '--entrypoint',
                    'python',
                    tool_image,
                    '-B',
                    '-m',
                    'tests.integrations.combined_native_source_clock_enrollment_fixture_4800',
                    'child',
                    'metadata-service',
                ]
                metadata_error = tempfile.TemporaryFile(mode='w+t')
                metadata_proc = subprocess.Popen(
                    metadata_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, stderr=metadata_error
                )
                metadata_proc.stdin.write(
                    json.dumps(
                        {
                            k: packet[k]
                            for k in ('scope', 'volume', 'owner_pin', 'catalog', 'catalog_fingerprint', 'pin_token')
                        }
                    )
                    + '\n'
                )
                metadata_proc.stdin.flush()
                require(metadata_proc.stdout.readline().strip() == 'READY')

                def read_pin(role):
                    process = metadata_proc if role.startswith('provider:') else custody_proc
                    process.stdin.write(role + '\n')
                    process.stdin.flush()
                    line = process.stdout.readline()
                    if not line:
                        failure_hint(metadata_error if role.startswith('provider:') else custody_error)
                        audit_size()
                    require(bool(line) and len(line) <= 512)
                    return json.loads(line)

                host_ports = stock.ProtectedNativeSetupHostPorts(
                    read_scope=lambda: scope,
                    read_owner_authorities=lambda: (
                        owner.public_key().public_bytes_raw(),
                        tuple(bytes.fromhex(k) for k in prior.roots),
                    ),
                    read_native_pin=read_pin,
                    read_policy_generation=lambda: None,
                    read_catalog_fingerprint=lambda: packet['catalog_fingerprint'],
                    read_catalog_approval=lambda: packet['catalog_fingerprint'],
                    read_intent_approval=lambda: packet.get('intent_fingerprint'),
                    read_package_fingerprint=lambda: packet.get('package_fingerprint'),
                    read_renewal_approval=lambda: None,
                    read_role_mounts=read_roles,
                )

                def stock_request(phase):
                    return dict(
                        scope=scope,
                        phase=phase,
                        catalog_fingerprint=packet['catalog_fingerprint'],
                        predecessor_fingerprint=None,
                        catalog_wire=packet['catalog'],
                        predecessor_wire=None,
                        issued_at=packet['package_issued'],
                        expires_at=packet['package_expires'],
                        intent_fingerprint=None if phase == 'prepare-package' else packet['intent_fingerprint'],
                        package_fingerprint=None if phase == 'prepare-package' else packet['package_fingerprint'],
                        package_wire=packet['package_wire'] if phase == 'publish-package' else None,
                    )

                def stock_phase(phase):
                    result = stock.launch_native_setup_phase(stock_request(phase), checkout=str(repo), ports=host_ports)
                    require(
                        result['registered_count'] == 1
                        and result['unavailable_count'] == 3
                        and not result['execution_authorized']
                    )
                    print('STOCK_NATIVE_PHASE=' + phase + '; ' + result['state'], flush=True)
                    return result

                prepared = stock_phase('prepare-package')
                prepared_package = dict(
                    intent=prepared['intent_wire'], intent_fingerprint=prepared['intent_fingerprint']
                )
            else:
                prepared_package = json.loads(run('prepare-package', packet, mounts['reader_mounts']))
            from scripts.devcontainer import combined_native_host_package_signer as host_package

            review_wire = bytes.fromhex(prepared_package['intent'])
            approval_ref = prepared_package['intent_fingerprint']
            package_wire = host_package.sign_approved_native_installation_package(
                read_scope=lambda: scope,
                read_owner_key=lambda: owner.public_key().public_bytes_raw(),
                read_intent=lambda: review_wire,
                read_approval=lambda: approval_ref,
                read_catalog=lambda: catalog,
                read_catalog_fingerprint=lambda: packet['catalog_fingerprint'],
                clock=lambda: datetime.now(UTC),
            )
            packet.update(
                intent_fingerprint=approval_ref,
                package_fingerprint=sha256(package_wire).hexdigest(),
                package_wire=package_wire.hex(),
            )
            print('MANAGED_SOURCE_PACKAGE_HOST_SIGNATURE=PASS; exact fixture approval, two host signatures', flush=True)

            def create_dirs(mount_rows):
                paths = []
                for mount in mount_rows:
                    fields = dict(field.split('=', 1) if '=' in field else (field, True) for field in mount.split(','))
                    require(
                        fields['type'] == 'volume'
                        and fields['source'] == volume
                        and fields['volume-subpath'].startswith(project + '/combined-independent-witness/')
                    )
                    paths.append(fields['volume-subpath'])
                if paths:
                    print(
                        run(
                            'prepare-package-dirs',
                            {**packet, 'paths': sorted(set(paths))},
                            (f'type=volume,source={volume},target=/fixture,volume-nocopy',),
                        ),
                        flush=True,
                    )

            def install_role_mounts(selected_roles):
                role_plan.update(selected_roles)
                create_dirs(tuple(m for rows in role_plan.values() for m in rows))
                # Inert, disposable mount-only containers. Verify actual Docker
                # mount configuration and running mount records; no role code.
                for role, role_mounts in role_plan.items():
                    command = [
                        'run',
                        '-d',
                        '--pull',
                        'never',
                        '--network',
                        'none',
                        '--user',
                        '1000:1000',
                        '--read-only',
                        '--cap-drop',
                        'ALL',
                        '--security-opt',
                        'no-new-privileges:true',
                    ]
                    if any(not mount.endswith(',readonly') for mount in role_mounts):
                        command[command.index('--user') + 1] = '0:0'
                    for mount in role_mounts:
                        command += ['--mount', mount]
                    command += ['--entrypoint', 'sh', tool_image, '-ec', 'sleep 900']
                    cid = docker(*command)
                    require(re.fullmatch(r'[a-f0-9]{64}', cid) is not None)
                    role_children[role] = cid
                require(read_roles() == role_plan)
                audit_size()

            if stock_job:
                from scripts.devcontainer.combined_native_setup_host_cycle import (
                    ProtectedNativeSetupCyclePorts,
                    install_approved_native_setup,
                )

                cycle_ports = ProtectedNativeSetupCyclePorts(
                    host=host_ports,
                    prepare_public_directories=create_dirs,
                    install_public_role_mounts=install_role_mounts,
                    clock=lambda: datetime.now(UTC),
                )
                observed = install_approved_native_setup(
                    stock_request('publish-package'), checkout=str(repo), ports=cycle_ports
                )
                require(observed['state'] == 'setup_required' and observed['registered_count'] == 1)
                audit_size()
                print(
                    'STOCK_MANAGED_SOURCE_CYCLE=PASS; actual host sequence, networkless phases, bounded IPC, live isolated metadata, partial 1/4',
                    flush=True,
                )
                if stock_renewal:
                    from dataclasses import replace

                    previous = packet['catalog_fingerprint']
                    require(read_active() == previous)
                    # Actual host signer issues precisely one successor from the
                    # independently read active predecessor, not the source key.
                    renewal_approval = sha256(
                        canonical(
                            dict(
                                schema='kaori.automation.native_source_owner_renewal_job.v1',
                                operation='renew_exact_existing_sources',
                                scope=scope,
                                owner_public_key=packet['owner_pin'],
                                sources=payload['sources'],
                                maximum_lifetime_seconds=86400,
                                execution_authorized=False,
                                mutation_authorized=False,
                            )
                        )
                    ).hexdigest()
                    renewed_at = datetime.now(UTC)
                    renewed_end = datetime.fromisoformat(payload['expires_at']) + timedelta(minutes=15)
                    candidate = dict(payload, issued_at=renewed_at.isoformat(), expires_at=renewed_end.isoformat())
                    sig = owner_signer.sign_catalog_renewal(
                        canonical(candidate),
                        read_scope=lambda: scope,
                        read_owner_key=lambda: owner.public_key().public_bytes_raw(),
                        read_catalog=lambda: bytes.fromhex(packet['catalog']),
                        read_active_fingerprint=read_active,
                        read_renewal_approval=lambda: renewal_approval,
                        clock=lambda: datetime.now(UTC),
                        expires_at=renewed_end,
                    )
                    next_wire = canonical(dict(payload=candidate, signature=sig.hex()))
                    next_ref = sha256(next_wire).hexdigest()
                    require(next_ref != previous)
                    job_mounts = json.loads(
                        run('prepare-job', packet, (f'type=volume,source={volume},target=/fixture,volume-nocopy',))
                    )
                    require(job_mounts['writer'] != initial_mounts['writer'])
                    request = dict(
                        scope=scope,
                        phase='prepare-renewal',
                        catalog_fingerprint=next_ref,
                        predecessor_fingerprint=previous,
                        catalog_wire=next_wire.hex(),
                        predecessor_wire=packet['catalog'],
                        issued_at=renewed_at.isoformat(),
                        expires_at=min(
                            renewed_at + timedelta(minutes=5), datetime.fromisoformat(payload['expires_at'])
                        ).isoformat(),
                        intent_fingerprint=None,
                        package_fingerprint=None,
                        package_wire=None,
                    )
                    successor_ports = replace(
                        host_ports,
                        read_catalog_fingerprint=lambda: next_ref,
                        read_catalog_approval=lambda: next_ref,
                        read_renewal_approval=lambda: renewal_approval,
                        read_intent_approval=lambda: None,
                        read_package_fingerprint=lambda: None,
                    )
                    adopted = stock.launch_native_setup_phase(request, checkout=str(repo), ports=successor_ports)
                    require(adopted['state'] == 'renewal_prepared' and adopted['registered_count'] == 1)
                    recovered = stock.launch_native_setup_phase(
                        dict(request, phase='read-renewal'), checkout=str(repo), ports=successor_ports
                    )
                    require(recovered == dict(adopted, state='renewal_recorded') and read_active() == previous)
                    require(len(list(signer_dir.glob('native-source-renewal-*.pending'))) == 1)
                    require(len(list(signer_dir.glob('native-source-renewal-*.verified'))) == 1)
                    print(
                        'STOCK_NATIVE_PRESIGNED_RENEWAL=PASS; actual native prior source and exact read-only journal recovery; predecessor unchanged',
                        flush=True,
                    )
                return
            package_writer, package_reader = prepared_package['package_writer'], prepared_package['package_reader']
            status_writer, status_reader = prepared_package['status_writer'], prepared_package['status_reader']
            create_dirs((package_writer, status_writer))
            print(run('publish-package', packet, (*mounts['reader_mounts'], package_writer)), flush=True)
            install_role_mounts(json.loads(run('read-package', packet, (*mounts['reader_mounts'], package_reader))))
            readonly = (*mounts['reader_mounts'], package_reader, status_reader)
            print(run('publish-status', packet, (*mounts['reader_mounts'], package_reader, status_writer)), flush=True)
            audit_size()
            print(run('activate-package', packet, (*readonly, initial_mounts['writer'], active_mount)), flush=True)
            active_writer = active_mount.removesuffix(',readonly').replace(
                'target=/run/kaori/native-source-active', 'target=/run/kaori/native-source-active-writer'
            )
            print(run('select-package', packet, (*readonly, initial_mounts['reader'], active_writer)), flush=True)
            print(
                run(
                    'read-installed-package',
                    packet,
                    (*readonly, initial_mounts['reader'], active_mount),
                    user='1000:1000',
                ),
                flush=True,
            )
            return

        # Renewal is isolated from the active record; owner signature is
        # obtained from the exact existing fixture owner, never the source key.
        job_mounts = json.loads(
            run(
                'prepare-job',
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
        renewal_approval = sha256(
            canonical(
                {
                    'schema': 'kaori.automation.native_source_owner_renewal_job.v1',
                    'operation': 'renew_exact_existing_sources',
                    'scope': scope,
                    'owner_public_key': packet['owner_pin'],
                    'sources': payload['sources'],
                    'maximum_lifetime_seconds': 86400,
                    'execution_authorized': False,
                    'mutation_authorized': False,
                }
            )
        ).hexdigest()
        prepared = json.loads(
            run(
                'renew-managed',
                {
                    **packet,
                    'next_expires': (now + timedelta(minutes=20)).isoformat(),
                    'renewal_approval': renewal_approval,
                },
                (*mounts['reader_mounts'], job_mounts['writer']),
            )
        )
        require(prepared['recovered'] is False)
        recovered = json.loads(
            run(
                'renew-managed-recover',
                {
                    **packet,
                    'next_expires': (now + timedelta(minutes=20)).isoformat(),
                    'renewal_approval': renewal_approval,
                },
                (*mounts['reader_mounts'], job_mounts['reader']),
            )
        )
        require(recovered['recovered'] is True and recovered['catalog'] == prepared['catalog'])
        successor = recovered['catalog']
        require(len(list(signer_dir.glob('native-source-renewal-*.pending'))) == 1)
        require(len(list(signer_dir.glob('native-source-renewal-*.verified'))) == 1)
        print(
            'CLOCK_SOURCE_MANAGED_OWNER_JOURNAL=PASS; actual host OpenSSL signer and journal; second container read-only recovery',
            flush=True,
        )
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
        if metadata_proc is not None:
            if metadata_proc.poll() is None:
                try:
                    metadata_proc.stdin.write('STOP\n')
                    metadata_proc.stdin.flush()
                    metadata_proc.wait(timeout=15)
                except (OSError, subprocess.TimeoutExpired):
                    stop_exact_child(metadata_name, metadata_proc)
            metadata_proc.stdin.close()
            metadata_proc.stdout.close()
            metadata_error.close()
        if custody_proc is not None:
            if custody_proc.poll() is None:
                try:
                    custody_proc.stdin.write('STOP\n')
                    custody_proc.stdin.flush()
                    custody_proc.wait(timeout=15)
                except (OSError, subprocess.TimeoutExpired):
                    stop_exact_child(custody_name, custody_proc)
            custody_proc.stdin.close()
            custody_proc.stdout.close()
            if custody_error is not None:
                custody_error.close()
        for cid in role_children.values():
            docker('rm', '-f', cid)
        provider.close()
        docker('volume', 'rm', volume)
        docker('network', 'rm', network)
        owner_home.cleanup()


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'child':
        child(sys.argv[2])
    elif sys.argv[1:] == ['--host-job']:
        host(managed=True, stock_job=True)
    elif sys.argv[1:] == ['--host-renewal']:
        host(managed=True, stock_job=True, stock_renewal=True)
    elif sys.argv[1:] == ['--install']:
        host(managed=True)
    elif len(sys.argv) == 1:
        host()
    else:
        raise SystemExit(2)
