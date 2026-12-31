"""Actual concrete installer child jobs against a disposable TLS native provider.

Only the test harness substitutes disposable volume names and supplies a
synthetic initial installer binding/approval. Actual mount checks, native
provision, root stdin, pending pin result and scoped native role readback run
through production child code. No X300 or real installer authority.
"""

from __future__ import annotations

import base64
import json
import os
import re
import select
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

MODULE = 'tests.integrations.fresh_native_custody_job_fixture_4800'
TOOL_IMAGE = 'kaori-qa-operator-console-ui:local'


def require(ok, label):
    if not ok:
        raise RuntimeError('Disposable native job fixture: ' + label)


def run_job_fixture(*, project, cluster, revision, image, source, tls, net, root_token, bao, stock_parent=False, host_owner=False):
    suffix = project.removeprefix('kaori-dev-fresh-vscode-')
    require(re.fullmatch(r'[a-f0-9]{16}', suffix) is not None, 'project')
    require(net == project + '_default', 'disposable network')
    state, pin = ('kaori-fresh-job-qa-' + role + '-' + suffix for role in ('state', 'pin'))
    owned = []
    owner_temp = tempfile.TemporaryDirectory(prefix="kaori-fresh-fixture-owner-") if host_owner else None
    owner_ui = owner_server = None
    common = [
        'docker',
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--user',
        '0:0',
        '-i',
        '-v',
        str(source) + ':/work:ro',
        '-w',
        '/work',
    ]
    state_mount = f'type=volume,source={state},target=/fixture,volume-nocopy'
    pin_mount = f'type=volume,source={pin},target=/pin-fixture,volume-nocopy'

    def call(args, data=b'', *, refuse=False, timeout=120):
        result = subprocess.run(args, input=data, capture_output=True, timeout=timeout)
        # Only allowlisted phase status from the disposable stock harness,
        # never token material or raw native stderr.
        if result.returncode and not refuse:
            for row in result.stderr.decode('ascii', errors='ignore').splitlines():
                if re.fullmatch(r'FRESH_FIXTURE_STOCK_PHASE=(?:create|write|read|provision); (?:pass|refused)', row):
                    print(row, flush=True)
        require(result.returncode != 0 if refuse else result.returncode == 0, 'child exit')
        return result.stdout

    def fixture(mode, mounts, data=b'', extra=(), network='none', user='0:0'):
        args = common.copy()
        args[args.index('--network') + 1] = network
        args[args.index('--user') + 1] = user
        for mount in mounts:
            args.extend(['--mount', mount])
        if mode == 'verify':
            args.extend(
                [
                    '-e',
                    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                    '-e',
                    'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
                ]
            )
        args.extend(
            [TOOL_IMAGE, 'python', '-B', '-m', MODULE, mode, state, pin, project, cluster, revision, image, *extra]
        )
        return call(args, data)

    try:
        for volume in (state, pin):
            call(['docker', 'volume', 'create', '--label', 'kaori.qa.disposable=' + suffix, volume])
            owned.append(volume)
        owner = None
        if host_owner:
            from scripts.devcontainer import fresh_native_custody_host_exchange as host_exchange

            owner_home = Path(owner_temp.name).resolve()
            identity = suffix + 'a' * 48
            custody = owner_home / '.kaori-deployment-signers' / identity
            custody.mkdir(parents=True, mode=0o700)
            custody.parent.chmod(0o700)
            key = custody / 'root.key'
            call(['openssl', 'genpkey', '-algorithm', 'ED25519', '-out', str(key)])
            key.chmod(0o600)
            public_der = call(['openssl', 'pkey', '-in', str(key), '-pubout', '-outform', 'DER'])
            require(public_der.startswith(bytes.fromhex('302a300506032b6570032100')) and len(public_der) == 44,
                    'disposable host key')
            pin_raw = public_der[-32:]
            pin_file = custody / 'root.pub'
            pin_file.write_bytes(pin_raw.hex().encode() + bytes([10]))
            pin_file.chmod(0o600)
            from http.client import HTTPConnection
            from threading import Thread
            from unittest.mock import patch
            from urllib.parse import urlencode, urlsplit

            from scripts.devcontainer import fresh_native_custody_installer_ui as installer_ui

            owner_ui = installer_ui.InstallerUI()
            owner_server = Thread(target=owner_ui.server.serve_forever, daemon=True)
            owner_server.start()
            address = urlsplit(owner_ui.url)
            connection = HTTPConnection(address.hostname, address.port, timeout=5)
            connection.request('GET', address.path)
            response = connection.getresponse()
            require(response.status == 303, 'owner UI entry')
            cookie = response.getheader('Set-Cookie').split(';')[0]
            response.read()

            def owner_action(name, fields):
                connection.request('POST', '/', urlencode({'csrf': owner_ui.csrf, 'action': name, **fields}),
                    {'Content-Type': 'application/x-www-form-urlencoded', 'Cookie': cookie, 'Origin': owner_ui.origin})
                result = connection.getresponse()
                require(result.status == 303, 'owner UI decision')
                result.read()

            owner_action('prepare', {})
            require(owner_ui.decision == 'prepare', 'owner explicit setup selection')
            with patch.object(Path, 'home', return_value=owner_home):
                owner = host_exchange.start_selection(identity, revision, uuid4().hex,
                    check=lambda: (identity, revision), now=datetime.now(UTC))
        packet = json.loads(
            fixture(
                'prepare',
                [state_mount, pin_mount, f'type=bind,source={tls / "server.crt"},target=/fixture-ca.crt,readonly'],
                data=owner.pin.hex().encode() if owner else b'',
                extra=(str(source),),
            )
        )
        wire = packet['wire'].encode('ascii')
        expected = (packet['fingerprint'] + chr(10)).encode('ascii')

        def invoke(phase, data, *, wrong=False, refuse=False, timeout=120):
            args = ['docker', *packet['commands'][phase]]
            # Only the test wrapper substitutes disposable volume names; main() runs unchanged.
            idx = args.index(image)
            args[idx:idx] = ['--mount', f'type=bind,source={source / "tests"},target=/workspace/kaori/tests,readonly']
            mid = args.index('-m', idx)
            assert args[mid + 1] == 'scripts.devcontainer.fresh_native_custody_job'
            args[mid + 1 : mid + 2] = [MODULE, 'job', state, pin]
            if wrong:
                args[-2] = 'f' * 40
            return call(args, data, refuse=refuse, timeout=timeout)

        # Inspect the exact mounted native state before an approval generation
        # or root-bearing job exists. Independently compare the seeded public
        # digests and installed public pin, never a private provider secret.
        invoke('inspect', b'', wrong=True, refuse=True)
        inspected = invoke('inspect', b'')
        require(inspected == packet['inspection'].encode('ascii'), 'exact native owner inspection')
        print('FRESH_INSTALLER_JOB_OWNER_INSPECTION=PASS; offline exact binding and pin', flush=True)

        if owner is not None:
            from scripts.devcontainer import fresh_native_custody_exchange as exchange
            from scripts.devcontainer import fresh_native_custody_public as public_protocol
            binding = public_protocol.Binding(project, cluster, revision, image)
            value = public_protocol.qualify_cohort(binding, tuple(raw.encode('ascii') for raw in packet['intakes']), datetime.now(UTC))
            path = owner.directory / exchange.REQUEST
            path.write_bytes(exchange.request_wire(value, owner.nonce))
            path.chmod(0o600)

            def approve(selected):
                owner_ui.await_exact(selected.fingerprint)
                owner_action('approve', {'fingerprint': selected.fingerprint})
                return owner_ui.approved

            with patch.object(Path, 'home', return_value=owner_home):
                wire = host_exchange.respond(owner, check=lambda: (identity, revision),
                    inspect=lambda selected: invoke('inspect', b''), approve=approve, clock=lambda: datetime.now(UTC))
            require(exchange.verify_approval(wire, value, owner.pin, datetime.now(UTC))['cohort_fingerprint'] == value.fingerprint,
                    'actual host signature')
            fixture('owner-approval', [state_mount, pin_mount], data=wire)
            print('FRESH_INSTALLER_UI_HOST_APPROVAL=PASS; local UI decision, actual offline native inspection, disposable host signer', flush=True)

        if stock_parent:
            # Cached stock operator runtime only. No live project mounts,
            # no application dependencies; exact candidate source is RO.
            available = subprocess.check_output(
                [
                    'docker',
                    'image',
                    'ls',
                    '--filter',
                    'reference=kaori-dev-portable-operator:*',
                    '--format',
                    '{{.Repository}}:{{.Tag}}',
                ],
                text=True,
                timeout=15,
            ).splitlines()
            # Fixture runtime selection only: exact cached image ID, no build/pull.
            op_tag = next(
                (tag for tag in available if re.fullmatch(r'kaori-dev-portable-operator:[a-f0-9]{40}', tag)), None
            )
            require(op_tag is not None, 'cached portable operator unavailable')
            op_id = subprocess.check_output(
                ['docker', 'image', 'inspect', op_tag, '--format', '{{.Id}}'], text=True, timeout=15
            ).strip()
            require(re.fullmatch(r'sha256:[a-f0-9]{64}', op_id) is not None, 'cached operator runtime')
            socket_gid = os.stat('/var/run/docker.sock').st_gid
            parent_args = [
                'docker',
                'run',
                '--rm',
                '--pull',
                'never',
                '--network',
                'none',
                '--read-only',
                '--user',
                '1000:1000',
                '--group-add',
                str(socket_gid),
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--log-driver',
                'none',
                '-i',
                '--mount',
                'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock',
                '--mount',
                state_mount,
                '--mount',
                f'type=bind,source={source},target=/work,readonly',
                '-w',
                '/work',
                '--entrypoint',
                'python3',
                op_id,
                '-S',
                '-B',
                '-m',
                'tests.integrations.fresh_native_custody_portable_launch_fixture_4800',
                state,
                pin,
                project,
                cluster,
                revision,
                image,
                str(source),
            ]
            pending = call(parent_args, root_token.encode('ascii') + bytes([10]), timeout=220)
            print(
                'FRESH_INSTALLER_STOCK_PARENT=PASS; actual dependency-free launch, lease, claim and pending storage',
                flush=True,
            )
        else:
            invoke('create', wire, wrong=True, refuse=True)
            invoke('create', wire + b' ', refuse=True)
            require(invoke('create', wire) == expected, 'generation child')
            require(invoke('write', wire) == expected, 'delivery child')
            require(invoke('read', b'') == expected, 'readback child')
            invoke('write', wire, refuse=True)
            print('FRESH_INSTALLER_JOB_DELIVERY=PASS; actual protected child entrypoints', flush=True)
            # Test-only reservation emulates parent after actual independent readback.
            fixture('claim', [state_mount], extra=(packet['fingerprint'], packet['nonce']))
            private = root_token.encode('ascii') + bytes([10])
            # A correct receipt/claim and transient root cannot authorize the
            # root-bearing child without the live parent lock.
            invoke('provision', private, refuse=True)
            holder_name = 'kaori-fresh-job-qa-lease-' + suffix
            holder = subprocess.Popen(
                [
                    'docker',
                    'run',
                    '--rm',
                    '--pull',
                    'never',
                    '--network',
                    'none',
                    '--user',
                    '1000:1000',
                    '-i',
                    '--name',
                    holder_name,
                    '--label',
                    'kaori.qa.disposable=' + suffix,
                    '--mount',
                    f'type=volume,source={state},volume-subpath={project}/fresh-custody-native-lease.json,target=/lease.json,readonly',
                    '--entrypoint',
                    'python',
                    TOOL_IMAGE,
                    '-B',
                    '-c',
                    'import fcntl,sys; f=open("/lease.json","rb"); fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB); print("READY",flush=True); sys.stdin.read(1)',
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            try:
                require(
                    select.select([holder.stdout], [], [], 30)[0] and holder.stdout.readline().strip() == b'READY',
                    'parent lock holder',
                )
                pending = invoke('provision', private, timeout=140)
            finally:
                if holder.poll() is None:
                    holder.stdin.write(b'x')
                    holder.stdin.flush()
                    holder.wait(timeout=15)
            del private
            print('FRESH_INSTALLER_JOB_LIVE_PARENT_LEASE=PASS; absent lease refused before root use', flush=True)
        parsed = json.loads(pending)
        require(
            parsed['cohort_fingerprint'] == packet['fingerprint'] and sum(len(g) for g in parsed['pins']) == 10,
            'pending exact 2+2+6 pins',
        )
        print('FRESH_INSTALLER_JOB_NATIVE_PROVISION=PASS; ten exact roles, bounded stdin', flush=True)
        # Actual provider retirement; no repeated production-role creation.
        require(bao(['token', 'revoke', '-self'], token=root_token).returncode == 0, 'disposable root retire')
        require(bao(['token', 'lookup'], token=root_token).returncode != 0, 'retired root denied')
        print('FRESH_INSTALLER_JOB_ROOT_RETIREMENT=PASS', flush=True)
        result = fixture(
            'verify',
            [state_mount + ',readonly', f'type=bind,source={tls / "server.crt"},target=/fixture-ca.crt,readonly'],
            pending,
            network=net,
            user='0:0',
        )
        require(result.strip() == b'FRESH_INSTALLER_JOB_ROLE_READBACK=PASS', 'role readback')
        print(result.decode().strip(), flush=True)
        # The canonical registration/recovery completion is deliberately
        # fixture-simulated; root retirement above is actual.
        commands = json.loads(fixture('retirement-fixture', [state_mount], pending, extra=(str(source),)))
        for group in parsed['pins']:
            for purpose, expected_pin in group:
                args = ['docker', *commands[purpose]]
                idx = args.index(image)
                args[idx:idx] = [
                    '--mount',
                    f'type=bind,source={source / "tests"},target=/workspace/kaori/tests,readonly',
                ]
                mid = args.index('-m', idx)
                assert args[mid + 1] == 'scripts.devcontainer.fresh_native_custody_pin_job'
                args[mid + 1 : mid + 2] = [MODULE, 'pin-job', state, pin]
                require(call(args, timeout=60).strip() == expected_pin.encode(), 'actual single-purpose pin child')
        print(
            'FRESH_INSTALLER_JOB_RETIREMENT_PIN_CHILDREN=PASS; ten exact roles; registration/recovery marker simulated',
            flush=True,
        )
    finally:
        if owner_server is not None:
            owner_ui.server.shutdown()
            owner_server.join(timeout=5)
            owner_ui.server.server_close()
        if owner_temp is not None:
            owner_temp.cleanup()
        for volume in owned:
            label = subprocess.check_output(
                ['docker', 'volume', 'inspect', '--format', '{{index .Labels "kaori.qa.disposable"}}', volume],
                text=True,
                timeout=15,
            ).strip()
            require(label == suffix, 'owned cleanup')
            deadline = time.monotonic() + 20
            while subprocess.check_output(['docker', 'ps', '-aq', '--filter', 'volume=' + volume],
                                          timeout=15).strip():
                require(time.monotonic() < deadline, 'disposable transient volume still in use')
                time.sleep(0.5)
            subprocess.run(['docker', 'volume', 'rm', volume], check=True, stdout=subprocess.DEVNULL, timeout=15)
        print('FRESH_INSTALLER_JOB_DISPOSABLE_CLEANUP=PASS', flush=True)


def _save(path, data, mode=0o600, uid=1000):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as f:
        f.write(data)
    path.chmod(mode)
    os.chown(path, uid, uid)


def _child():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.credential_version_proof import canonical_statement
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
        TransitIssuerBinding,
        qualify_transit_public_key,
    )
    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
    from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_workload_identity as identity
    from scripts import worker_custody_recovery as recovery
    from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
    from scripts.devcontainer import fresh_native_custody_delivery as delivery
    from scripts.devcontainer import fresh_native_custody_job as job
    from scripts.devcontainer import fresh_native_custody_ports as ports
    from scripts.devcontainer import fresh_native_custody_public as public
    from scripts.devcontainer import fresh_native_custody_records as records
    from scripts.devcontainer import fresh_native_custody_retirement as finish
    from scripts.devcontainer import portable_worker_custody_setup as worker_setup

    mode, state_volume, pin_volume = sys.argv[1:4]
    if mode == 'job':
        phase, project, cluster, revision, image, *extra = sys.argv[4:]
    else:
        project, cluster, revision, image = sys.argv[4:8]
    suffix = project.removeprefix('kaori-dev-fresh-vscode-')
    require(re.fullmatch(r'[a-f0-9]{16}', suffix) is not None, 'disposable identity')
    require(
        state_volume == 'kaori-fresh-job-qa-state-' + suffix and pin_volume == 'kaori-fresh-job-qa-pin-' + suffix,
        'disposable volume scope',
    )
    binding = cohort.FreshCustodyBinding(project, cluster, revision, image)
    ports.VOLUME = worker_setup.VOLUME = state_volume
    delivery._issuer_volume = lambda binding: pin_volume
    now = datetime.now(UTC)
    state = Path('/fixture') / project

    def public_value():
        raw = tuple((state / relative / 'intake.json').read_bytes() for relative in records.GROUPS)
        return cohort.prepare_fresh_custody_cohort(
            binding=binding,
            ports=cohort.FreshCustodyReadPorts(lambda: binding, lambda: raw, lambda: datetime.now(UTC), lambda: None),
        )

    if mode == 'job':
        sys.argv = [MODULE, phase, project, cluster, revision, image, *extra]
        job.main()
        return
    if mode == 'pin-job':
        from scripts.devcontainer import fresh_native_custody_pin_job as pin_job

        sys.argv = [MODULE, project, cluster, revision, image, sys.argv[8]]
        pin_job.main()
        return
    if mode == 'retirement-fixture':
        value = public_value()
        binding_public = public.Binding(**asdict(binding))
        host_value = public.qualify_cohort(binding_public, value.raw_intakes, value.preparation_time)
        raw = public.pending_record(host_value, sys.stdin.buffer.read(4097))
        # Synthetic surrounding registration/recovery marker, written only
        # after actual fixture root retirement; not acceptance of live setup.
        if (state / public.PENDING_FILE).exists():
            stored = (state / public.PENDING_FILE).read_bytes()
            public.read_pending_record(binding_public, value.raw_intakes, stored)
            require(
                public.canonical(json.loads(stored)['pending']) == public.canonical(json.loads(raw)['pending']),
                'stock pending record',
            )
            raw = stored
        else:
            _save(state / public.PENDING_FILE, raw)
        _save(state / finish.MARKER, (revision + ' ' + cluster + chr(10)).encode())
        record = public.read_pending_record(binding_public, value.raw_intakes, raw)
        print(
            json.dumps(
                {
                    purpose: finish.pin_command(record, purpose, checkout=sys.argv[8])
                    for group in record.pins
                    for purpose, _ in group
                }
            )
        )
        return
    if mode == 'prepare':
        state.mkdir(parents=True, mode=0o700)
        os.chown(state, 1000, 1000)
        for index, relative in enumerate(records.GROUPS):
            runtime, technical = index == 1, index == 2
            purposes = recovery.purposes(runtime, technical)
            keys = [rsa.generate_private_key(public_exponent=65537, key_size=3072) for _ in purposes]
            plan = recovery.exact_plan(
                project, cluster, [k.public_key() for k in keys], runtime=runtime, technical=technical
            )
            packet = {
                'schema': recovery.schema(runtime, technical),
                **asdict(binding),
                'plan_fingerprint': plan.fingerprint,
                'issued_at': now.isoformat(),
                'expires_at': (now + timedelta(minutes=15)).isoformat(),
            }
            for purpose, key in zip(purposes, keys, strict=True):
                packet[purpose + '_public_key'] = (
                    key.public_key()
                    .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
                    .decode('ascii')
                )
                _save(
                    state / relative / 'identities' / (purpose + '.pem'),
                    key.private_bytes(
                        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                    ),
                )
            _save(state / relative / 'intake.json', recovery.canonical(packet))
        for name, data in (
            ('prepared-source', (revision + chr(10)).encode()),
            ('native-schema-ready', (revision + ' ' + cluster + chr(10)).encode()),
            ('native-preinit', b''),
            (records.PREPARATION_CLAIM, records.preparation_record(asdict(binding))),
            ('public-ca.crt', Path('/fixture-ca.crt').read_bytes()),
        ):
            _save(state / name, data)
        value = public_value()
        parent = state / 'combined-independent-witness/fresh-custody-approval'
        parent.mkdir(parents=True, mode=0o700)
        os.chown(parent, 1000, 1000)
        owner_input = sys.stdin.buffer.read(65)
        require(not owner_input or re.fullmatch(rb'[a-f0-9]{64}', owner_input) is not None, 'fixture owner public pin')
        owner = None if owner_input else Ed25519PrivateKey.generate()
        owner_pin = bytes.fromhex(owner_input.decode()) if owner_input else owner.public_key().public_bytes_raw()
        _save(Path('/pin-fixture/root.pub'), owner_pin.hex().encode() + bytes([10]), 0o444, 0)
        payload = {
            'schema': ports.SCHEMA,
            'binding': asdict(binding),
            'cohort_fingerprint': value.fingerprint,
            'decision': 'approve',
            'operation': 'prepare_fresh_custody_cohort',
            'issued_at': now.isoformat(),
            'expires_at': (now + timedelta(minutes=15)).isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
            'provider_registration_authorized': False,
        }
        wire = b''
        if owner is not None:
            wire = canonical_statement({'payload': payload, 'signature': owner.sign(canonical_statement(payload)).hex()})
            _save(state / 'fixture-owner-approval.json', wire)
        nonce = uuid4().hex
        commands = {
            phase: job.job_command(
                value, checkout=sys.argv[8], phase=phase, lease_nonce=nonce if phase == 'provision' else None
            )
            for phase in job.PHASES
        }
        inspection = canonical_statement(
            {
                'schema': 'kaori.native_fresh_custody.independent_inspection.v1',
                'binding': asdict(binding),
                'cohort_fingerprint': value.fingerprint,
                'intake_sha256': [sha256((state / relative / 'intake.json').read_bytes()).hexdigest()
                                  for relative in records.GROUPS],
                'owner_pin_sha256': sha256(owner_pin).hexdigest(),
                'execution_authorized': False,
                'mutation_authorized': False,
                'provider_registration_authorized': False,
            }
        )
        print(json.dumps({'wire': wire.decode(), 'fingerprint': value.fingerprint, 'commands': commands,
                          'nonce': nonce, 'inspection': inspection.decode(), 'intakes': [raw.decode('ascii') for raw in value.raw_intakes]}))
    elif mode == 'owner-approval':
        from scripts.devcontainer import fresh_native_custody_exchange as exchange
        value = public_value()
        host_value = public.qualify_cohort(public.Binding(**asdict(binding)), value.raw_intakes, datetime.now(UTC))
        raw = sys.stdin.buffer.read(4097)
        pin = bytes.fromhex(Path('/pin-fixture/root.pub').read_text().strip())
        exchange.verify_approval(raw, host_value, pin, datetime.now(UTC))
        _save(state / 'fixture-owner-approval.json', raw)
    elif mode == 'claim':
        value = public_value()
        require(value.fingerprint == sys.argv[8], 'exact test reservation')
        _save(state / records.PROVISION_CLAIM, records.provision_claim(asdict(binding), value.fingerprint))
        _save(state / job.NATIVE_LEASE, job.lease_wire(value, sys.argv[9], datetime.now(UTC)))
    elif mode == 'verify':
        value = public_value()
        pending = job.read_pending(value, sys.stdin.buffer.read(4097))
        transport = KV2HTTPTransport(
            endpoint='https://secret-store:8200',
            policy=KV2TransportPolicy(
                provider_label='OpenBao',
                allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
                ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
            ),
        )
        for index, group in enumerate(pending.pins):
            for purpose, expected in group:
                key = serialization.load_pem_private_key(
                    (state / records.GROUPS[index] / 'identities' / (purpose + '.pem')).read_bytes(), password=None
                )
                authority, policy, mount, name = identity.worker_custody_contract(project, purpose)
                token = identity._runtime_login(
                    transport, cluster_id=cluster, key=key, authority=authority, role='custodian', policy=policy
                )
                code, body = transport._request(f'/v1/{mount}/keys/{name}', token=token)
                require(code == 200, 'native role pin')
                raw = base64.b64decode(body['data']['keys']['1']['public_key'], validate=True)
                bind = TransitIssuerBinding(
                    'openbao', 'https://secret-store:8200', cluster, '', mount, name, 1, sha256(raw).hexdigest()
                )
                require(
                    qualify_transit_public_key(body['data'], bind) == raw and raw.hex() == expected, 'native key match'
                )
                another = next(p for g in pending.pins for p, _ in g if p != purpose)
                _, _, other_mount, other_name = identity.worker_custody_contract(project, another)
                denied, _ = transport._request(f'/v1/{other_mount}/keys/{other_name}', token=token)
                require(denied == 403, 'cross-role denied')
                del token
        print('FRESH_INSTALLER_JOB_ROLE_READBACK=PASS')
    else:
        raise SystemExit('Disposable child mode only')


if __name__ == '__main__':
    _child()
