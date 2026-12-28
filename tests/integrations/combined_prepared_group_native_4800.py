"""Actual four-role readiness in a fully disposable, network-isolated fixture.

Synthetic deployment keys and startup envelope only; DB and OpenBao endpoints
are intentionally absent. Exact production role entrypoints and mounts run,
one synthetic reviewer scope proof only. No stored user credentials, material,
runtime authority, worker, or host access. No live qualification claim.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from tests.integrations.combined_prepared_roles_native_4800 import (
    ROLES,
    checked,
    docker,
    isolated_contract,
    parse_mount,
    require,
)

MODULE = 'tests.integrations.combined_prepared_group_native_4800'
LABEL = 'org.kaori.qa.temporary'


def seed():
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

    from app.security.runtime_connection_contract import DATABASE_SCHEMA
    from scripts.devcontainer.provision_native_startup import (
        plan_runtime_authority_enrollment,
        plan_worker_custody_enrollment,
    )
    from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, _encode
    from scripts.worker_custody_recovery import RUNTIME_SCHEMA, SCHEMA, canonical

    packet = json.loads(sys.stdin.buffer.read())
    state = Path('/fixture-state').resolve(strict=True)
    authority = Path('/fixture-authority').resolve(strict=True)
    require(os.geteuid() == 0 and not list(state.iterdir()) and not list(authority.iterdir()))
    b, _, _ = isolated_contract(packet, 'owner')
    root = state / b.project
    require(root.is_relative_to(state) and root != state)
    roots = {
        k: ed25519.Ed25519PrivateKey.generate()
        for k in ('review', 'measurement', 'admission', 'transition', 'reviewer', 'observer', 'provenance')
    }
    workload = {
        k: rsa.generate_private_key(public_exponent=65537, key_size=3072)
        for k in ('review', 'measurement', 'admission', 'transition')
    }

    if packet.get('publication_commit') is True:
        # Explicit independent disposable oracle only; never used in any
        # production entrypoint or mounted into owner/reviewer roles.
        oracle = Path('/fixture-oracle')
        require(oracle.is_dir() and not list(oracle.iterdir()))
        names = (
            ('observer', 'provenance')
            if packet.get('actual_signing') is True
            else ('observer', 'provenance', 'admission', 'transition')
        )
        for name in names:
            f = oracle / (name + '.pem')
            f.write_bytes(roots[name].private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
            f.chmod(0o600)

    def private(key):
        return key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())

    def public(key):
        return key.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo)

    def ref(key):
        return sha256(
            key.public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
        ).hexdigest()

    native_pins = {}
    if packet.get('actual_signing') is True:
        from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
            KV2HTTPTransport,
            KV2TransportPolicy,
        )
        from scripts.devcontainer import provision_native_startup as native

        require(packet.get('publication_commit') is True and os.getenv('KAORI_LOCAL_RECOVERY_TARGET') == b.project)
        token = packet.pop('fixture_bao_root')
        transport = KV2HTTPTransport(
            endpoint='https://secret-store:8200',
            policy=KV2TransportPolicy(
                provider_label='OpenBao',
                allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
                ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
            ),
        )
        for factory, purposes in (
            (plan_worker_custody_enrollment, ('review', 'measurement')),
            (plan_runtime_authority_enrollment, ('admission', 'transition')),
        ):
            plan = factory(
                project=b.project, cluster_id=b.cluster, **{k + '_key': workload[k].public_key() for k in purposes}
            )
            # Only this generated disposable root and exact fixture plan.
            pins = native.provision_worker_custody(
                transport=transport,
                root=token,
                plan=plan,
                authority_current=lambda fp: fp == plan.fingerprint,
            )
            require(set(pins) == set(purposes))
            native_pins.update({k: bytes.fromhex(v) for k, v in pins.items()})
        if packet.get('full_collect') is not True:
            del token

    def root_value(name):
        if name in native_pins:
            return native_pins[name]
        return roots[name].public_key().public_bytes_raw()

    def write(path, data):
        require(path.is_relative_to(root))
        path.parent.mkdir(parents=True, exist_ok=True)
        require(not path.exists())
        path.write_bytes(data)

    now = datetime.now(UTC)
    for name, purposes, schema, factory, out_schema in (
        (
            'worker-custody-provision',
            ('review', 'measurement'),
            SCHEMA,
            plan_worker_custody_enrollment,
            'kaori.worker_custody.local_provision.readback.v1',
        ),
        (
            'runtime-authority-provision',
            ('admission', 'transition'),
            RUNTIME_SCHEMA,
            plan_runtime_authority_enrollment,
            'kaori.runtime_authority.local_provision.readback.v1',
        ),
    ):
        plan = factory(
            project=b.project, cluster_id=b.cluster, **{k + '_key': workload[k].public_key() for k in purposes}
        )
        intake = canonical(
            {
                'schema': schema,
                'project': b.project,
                'cluster': b.cluster,
                'source': b.native_source,
                'image': b.image,
                'issued_at': now.isoformat(),
                'expires_at': (now + timedelta(minutes=15)).isoformat(),
                'plan_fingerprint': plan.fingerprint,
                **{k + '_public_key': public(workload[k]).decode('ascii') for k in purposes},
            }
        )
        out = canonical(
            {
                'schema': out_schema,
                'project': b.project,
                'cluster': b.cluster,
                'source': b.native_source,
                'image': b.image,
                'plan_fingerprint': plan.fingerprint,
                'intake_sha256': sha256(intake).hexdigest(),
                'pins': {k: root_value(k).hex() for k in purposes},
            }
        )
        write(root / name / 'intake.json', intake)
        write(root / name / 'output/public-pins.json', out)
        for k in purposes:
            write(root / name / 'identities' / (k + '.pem'), private(workload[k]))
    p = PrincipalAppointment(
        b.project,
        b.cluster,
        b.connection_id,
        b.native_source,
        *(root_value(k) for k in ('reviewer', 'observer', 'provenance')),
        ref(workload['review']),
        ref(workload['measurement']),
        root_value('review'),
        root_value('measurement'),
    )
    write(root / 'worker-deployment-principals/registration/appointment.json', _encode(p))
    write(root / 'worker-deployment-principals/reviewer/identity.pem', private(roots['reviewer']))
    broker = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    write(root / 'ssh-material-broker/public.pem', public(broker))
    write(root / 'ssh-material-broker/public-pin', ref(broker).encode('ascii') + b'\n')
    if packet.get('worker_start') is True:
        write(root / 'ssh-material-broker/identity.pem', private(broker))
    collection = None
    if packet.get('full_collect') is True:
        from tests.integrations.combined_native_material_fixture_4800 import provision_disposable_broker

        require(packet.get('actual_signing') is True)
        collection = provision_disposable_broker(packet, b, broker, token)
        del token

    if packet.get('include_decisions') is True:
        write(root / 'worker-deployment-principals/observer/identity.pem', private(roots['observer']))
    if packet.get('include_publication') is True:
        write(root / 'worker-deployment-principals/provenance/identity.pem', private(roots['provenance']))
    # Startup reader validates only the protected native envelope. This
    # isolated network has no db or secret-store service; never call either.
    write(
        root / 'startup/postgresql-runtime.json',
        canonical(
            {
                'version': 1,
                'material': {
                    'schema': DATABASE_SCHEMA,
                    'DATABASE_URL': 'postgresql://kaori_runtime:fixture-only-no-server@db:5432/kaori?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt',
                },
            }
        ),
    )
    write(root / 'ca/ca.crt', b'fixture-only-no-server')
    write(
        root / 'public-ca.crt',
        Path('/fixture-ca.crt').read_bytes() if packet.get('actual_signing') is True else b'fixture-only-no-server',
    )
    for path in state.rglob('*'):
        os.chown(path, 1000, 1000)
        path.chmod(0o700 if path.is_dir() else 0o600)
    for k, name in (
        ('review', 'root.pub'),
        ('measurement', 'runtime-root.pub'),
        ('admission', 'runtime-admission-root.pub'),
        ('transition', 'transition-root.pub'),
    ):
        path = authority / name
        path.write_bytes(root_value(k).hex().encode('ascii') + b'\n')
        path.chmod(0o444)
    authority.chmod(0o755)
    if packet.get('include_publication') is True:
        attempts = root / 'worker-combined-technical/attempts'
        attempts.mkdir(parents=True, mode=0o755)
        attempts.parent.chmod(0o755)
    print(
        json.dumps(
            {
                'appointment': _encode(p).hex(),
                'broker_pin': ref(broker),
                **({'collection': collection} if collection is not None else {}),
            }
        )
    )


def controller():
    from dataclasses import replace

    from scripts.devcontainer.worker_authority_principals import parse_appointment, verify_role_proof
    from scripts.devcontainer.worker_combined_technical_decision_group import PreparedNativeDecisionGroup
    from scripts.devcontainer.worker_combined_technical_lifecycle_role import PreparedLifecycleObserver
    from scripts.devcontainer.worker_combined_technical_prepared_group import PreparedCombinedRoleGroup
    from scripts.devcontainer.worker_combined_technical_public_release import CombinedPublicRelease
    from scripts.devcontainer.worker_combined_technical_publication_group import PreparedPublicationGroup
    from scripts.devcontainer.worker_combined_technical_registry_role import PreparedCombinedRegistry
    from scripts.devcontainer.worker_combined_technical_request_transport import request_read_ref, request_wire
    from scripts.devcontainer.worker_ledger_transport import decode_read_proof

    packet = json.loads(sys.stdin.buffer.read())
    b, reservation, _ = isolated_contract(packet, 'owner')
    p = parse_appointment(bytes.fromhex(packet['appointment']))
    require(p.project == b.project and p.cluster == b.cluster and p.connection_id == b.connection_id)
    b = replace(b, appointment=bytes.fromhex(packet['appointment']))
    label = LABEL + '=' + b.project
    native = PreparedCombinedRoleGroup(
        b,
        reservation,
        packet['request_fp'],
        docker=lambda *args: docker(args[0], '--label', label, *args[1:]) if args[0] == 'create' else docker(*args),
    )
    publication = (
        PreparedPublicationGroup(
            b,
            reservation,
            packet['request_fp'],
            docker=lambda *args: docker(args[0], '--label', label, *args[1:]) if args[0] == 'create' else docker(*args),
        )
        if packet.get('include_publication') is True
        else None
    )
    observer = (
        PreparedLifecycleObserver(
            b,
            reservation,
            packet['request_fp'],
            broker_pin=packet['broker_pin'],
            gate_image='sha256:' + '1' * 64,
            docker=lambda *args: docker(args[0], '--label', label, *args[1:]) if args[0] == 'create' else docker(*args),
        )
        if packet.get('include_publication') is True
        else None
    )
    registry = None
    if packet.get('include_publication') is True:
        registry = PreparedCombinedRegistry(
            b,
            reservation,
            packet['request_fp'],
            docker=lambda *args: docker(args[0], '--label', label, *args[1:]) if args[0] == 'create' else docker(*args),
        )
    release = registry.public_release if registry is not None else CombinedPublicRelease(b, reservation)
    decisions = (
        PreparedNativeDecisionGroup(
            b,
            reservation,
            packet['request_fp'],
            public_release=release,
            docker=lambda *args: docker(args[0], '--label', label, *args[1:]) if args[0] == 'create' else docker(*args),
        )
        if packet.get('include_decisions') is True
        else None
    )
    if packet.get('registry_only') is True:
        require(registry is not None)
        try:
            started = time.monotonic()
            registry.prepare_public(datetime.now(UTC) + timedelta(seconds=90))
            require(registry.binding_current())
            print(
                'ACTUAL_PREPARED_GROUP_ANONYMOUS_REGISTRY_READY=PASS; seconds=%.3f' % (time.monotonic() - started),
                flush=True,
            )
            proofs = registry.issue()
            require(proofs is not None and registry.issue() is None)
            print('ACTUAL_PREPARED_GROUP_REGISTRY_PROOFS=PASS; worker=1; ee=1; replay denied', flush=True)
        finally:
            require(registry.close(datetime.now(UTC) + timedelta(seconds=45)))
            print('ACTUAL_PREPARED_GROUP_REGISTRY_CLEANUP=PASS', flush=True)
        return
    start = time.monotonic()
    try:
        if registry is not None:
            registry.public_tools.prepare()
            require(registry.public_tools.current())
        deadline = datetime.now(UTC) + timedelta(seconds=90)
        native.create(deadline)
        print('ACTUAL_PREPARED_GROUP_CREATED=PASS; roles=4', flush=True)
        native.start(deadline)
        require(native.binding_current())
        print(
            'ACTUAL_PREPARED_GROUP_RUNNING_READY=PASS; roles=4; seconds=%.3f' % (time.monotonic() - start), flush=True
        )
        if decisions is not None:
            release.prepare()
            require(release.current())
            started = time.monotonic()
            decisions.create(deadline)
            print('ACTUAL_PREPARED_GROUP_DECISION_CREATED=PASS; roles=4', flush=True)
            decisions.start(deadline)
            require(
                decisions.binding_current()
                and native.binding_current()
                and not (set(decisions.ids.values()) & set(native.ids.values()))
            )
            print(
                'ACTUAL_PREPARED_GROUP_DECISION_RUNNING_READY=PASS; roles=4; seconds=%.3f'
                % (time.monotonic() - started),
                flush=True,
            )
        if publication is not None:
            publication.create(deadline)
            require(
                all(
                    publication._rows((ident,))[ident]['State']['Status'] == 'created'
                    for ident in publication.ids.values()
                )
            )
            print('ACTUAL_PREPARED_GROUP_PUBLICATION_CREATED=PASS; roles=2; not started', flush=True)
        if observer is not None:
            started = time.monotonic()
            observer.create(deadline)
            observer.start(deadline)
            require(observer.binding_current())
            print(
                'ACTUAL_PREPARED_GROUP_LIFECYCLE_OBSERVER_RUNNING=PASS; seconds=%.3f' % (time.monotonic() - started),
                flush=True,
            )
        if registry is not None:
            registry.create(deadline)
            require(
                registry._rows((registry.ids['provenance'],))[registry.ids['provenance']]['State']['Status']
                == 'created'
            )
            print('ACTUAL_PREPARED_GROUP_REGISTRY_CREATED=PASS; role=1; not started', flush=True)
        nonce = uuid4().hex * 2
        scope = {'request_fingerprint': packet['request_fp']}
        proof = decode_read_proof(
            native.exchange('combined-request-prove', request_wire(scope), 15, nonce), expected_nonce=nonce
        )
        require(
            proof is not None
            and verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation='read-combined-request',
                content_ref=request_read_ref(p, scope),
                nonce=nonce,
                now=datetime.now(UTC),
            )
        )
        print('ACTUAL_PREPARED_GROUP_SYNTHETIC_REVIEWER_PROOF=PASS; no DB or OpenBao contact', flush=True)
    finally:
        observer_clean = True
        if observer is not None:
            observer_clean = observer.close(datetime.now(UTC) + timedelta(seconds=45))
            if observer_clean:
                print('ACTUAL_PREPARED_GROUP_LIFECYCLE_OBSERVER_CLEANUP=PASS; no signing', flush=True)
        publication_clean = True
        if publication is not None:
            publication_clean = publication.close(datetime.now(UTC) + timedelta(seconds=45))
            if publication_clean:
                print('ACTUAL_PREPARED_GROUP_PUBLICATION_CLEANUP=PASS', flush=True)
            else:
                print(
                    'FIXTURE_REFUSED_AT='
                    + ','.join(role + ':' + stage for role, stage in publication.cleanup_refusals.items()),
                    file=sys.stderr,
                )
        decision_clean = True
        if decisions is not None:
            decision_clean = decisions.close(datetime.now(UTC) + timedelta(seconds=45))
            if decision_clean:
                print('ACTUAL_PREPARED_GROUP_DECISION_CLEANUP=PASS; no signing', flush=True)
            else:
                print(
                    'FIXTURE_REFUSED_AT='
                    + ','.join(role + ':' + stage for role, stage in decisions.cleanup_refusals.items()),
                    file=sys.stderr,
                )
        registry_clean = True
        if registry is not None:
            registry_clean = registry.close(datetime.now(UTC) + timedelta(seconds=45))
            if registry_clean:
                print('ACTUAL_PREPARED_GROUP_REGISTRY_CLEANUP=PASS', flush=True)
        elif release.attempted:
            registry_clean = release.close()
        clean = native.close(datetime.now(UTC) + timedelta(seconds=45))
        if not clean:
            print(
                'FIXTURE_REFUSED_AT=' + ','.join(role + ':' + stage for role, stage in native.cleanup_refusals.items()),
                file=sys.stderr,
            )
        require(clean)
        print('ACTUAL_PREPARED_GROUP_CONTAINER_CLEANUP=PASS', flush=True)
        require(decision_clean and publication_clean and observer_clean and registry_clean)


def derive_decisions():
    from scripts.devcontainer.worker_combined_technical_decision_role import ROLES, decision_role_args

    packet = json.loads(sys.stdin.buffer.read())
    b, reservation, _ = isolated_contract(packet, 'owner')
    from scripts.devcontainer.worker_combined_technical_public_release import release_digest

    pin = release_digest(Path('/workspace/kaori'))
    print(
        json.dumps(
            {
                role: decision_role_args(
                    b, reservation, packet['request_fp'], role, release_digest=pin if role == 'measurement' else None
                )
                for role in ROLES
            }
        )
    )


def derive_publication():
    from scripts.devcontainer.worker_combined_technical_publication_role import ROLES, publication_role_args

    packet = json.loads(sys.stdin.buffer.read())
    b, reservation, _ = isolated_contract(packet, 'owner')
    print(json.dumps({role: publication_role_args(b, reservation, role) for role in ROLES}))


def host(image, controller_image, include_decisions=False, include_publication=False, registry_only=False):
    require(all(re.fullmatch(r'sha256:[a-f0-9]{64}', x) for x in (image, controller_image)))
    root = Path(__file__).resolve().parents[2]
    require(str(root).startswith('/tmp/kaori-combined-app-'))
    key = uuid4().hex[:16]
    project = 'kaori-dev-fresh-vscode-' + key
    volume = 'kaori-qa-prepared-' + key
    label = LABEL + '=' + project
    packet = {
        'project': project,
        'volume': volume,
        'image': image,
        'checkout': str(root),
        'cluster': str(uuid4()),
        'task_id': str(uuid4()),
        'nonce': uuid4().hex * 2,
        'request_fp': uuid4().hex * 2,
        'include_decisions': include_decisions,
        'include_publication': include_publication,
        'registry_only': registry_only,
    }
    common = [
        'docker',
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--read-only',
        '--log-driver',
        'none',
        '--mount',
        f'type=bind,source={root},target=/workspace/kaori,readonly',
        '--workdir',
        '/workspace/kaori',
        '--entrypoint',
        'python',
        '-i',
    ]
    args = json.loads(
        checked(
            [*common, image, '-B', '-m', 'tests.integrations.combined_prepared_roles_native_4800', 'derive'],
            data=json.dumps(packet).encode(),
        )
    )
    require(set(args) == set(ROLES))
    if include_decisions:
        decision_args = json.loads(
            checked([*common, image, '-B', '-m', MODULE, 'derive-decisions'], data=json.dumps(packet).encode())
        )
        require(set(decision_args) == {'measurement', 'reviewer', 'admission', 'transition'})
        args.update({'decision-' + k: v for k, v in decision_args.items()})
    if include_publication:
        pub_args = json.loads(
            checked([*common, image, '-B', '-m', MODULE, 'derive-publication'], data=json.dumps(packet).encode())
        )
        require(set(pub_args) == {'writer', 'readback'})
        args.update({'publication-' + k: v for k, v in pub_args.items()})
    release_nonce = sha256(b'kaori.combined.public-release.v1\0' + packet['nonce'].encode('ascii')).hexdigest()
    release_volume = project + '-result-identity-' + release_nonce
    tools_nonce = sha256(b'kaori.combined.public-tools.v1\0' + packet['nonce'].encode('ascii')).hexdigest()
    tools_volume = project + '-result-identity-' + tools_nonce
    volumes = set()
    for command in args.values():
        for i, arg in enumerate(command):
            if arg == '--mount':
                m = parse_mount(command[i + 1])
                if m['type'] == 'volume':
                    require(m['source'] == volume or m['source'].startswith(project + '-'))
                    if m['source'] == volume:
                        require(m['volume-subpath'].startswith(project + '/'))
                    if m['source'] != release_volume:
                        volumes.add(m['source'])
    require(volume in volumes and project + '-automation-worker-authority' in volumes)
    made = []
    network = None
    try:
        require(
            not (
                (volumes | {release_volume, tools_volume})
                & set(docker('volume', 'ls', '--format', '{{.Name}}').splitlines())
            )
        )
        for name in sorted(volumes):
            require(docker('volume', 'create', '--label', label, name) == name)
            made.append(name)
        seed_args = [
            *common,
            '--user',
            '0:0',
            '--mount',
            f'type=volume,source={volume},target=/fixture-state,volume-nocopy',
            '--mount',
            f'type=volume,source={project}-automation-worker-authority,target=/fixture-authority,volume-nocopy',
            image,
            '-B',
            '-m',
            MODULE,
            'seed',
        ]
        seeded = subprocess.run(seed_args, input=json.dumps(packet).encode(), capture_output=True, timeout=60)
        if seeded.returncode != 0:
            for line in seeded.stderr.decode().splitlines():
                if re.fullmatch(r'FIXTURE_REFUSED_AT=[A-Za-z0-9_.:,<>-]+', line):
                    print(line, flush=True)
        require(seeded.returncode == 0)
        generated = json.loads(seeded.stdout.decode().strip())
        require(
            set(generated) == {'appointment', 'broker_pin'}
            and re.fullmatch(r'[a-f0-9]+', generated['appointment']) is not None
            and re.fullmatch(r'[a-f0-9]{64}', generated['broker_pin']) is not None
        )
        packet.update(generated)
        network = docker('network', 'create', '--internal', '--label', label, project + '_default')
        require(re.fullmatch(r'[a-f0-9]{64}', network) is not None)
        command = [
            *common,
            '--user',
            '0:0',
            '--mount',
            'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock',
            '--tmpfs',
            '/tmp:rw,nosuid,nodev,size=64m',
            controller_image,
            '-B',
            '-m',
            MODULE,
            'group',
        ]
        with tempfile.TemporaryDirectory(prefix='kaori-qa-public-tools-') as folder:
            path = Path(folder)
            if include_publication:
                # Public tools only, no gh auth/config or network. Copy
                # exact cached cosign binary from a never-started container.
                gh = Path(shutil.which('gh') or '').resolve(strict=True)
                shutil.copyfile(gh, path / 'gh')
                require(
                    sha256((path / 'gh').read_bytes()).hexdigest()
                    == '2b97bfda7384af0f6015b4dbe90e5179e85d875e0f074d83b29a38c62ac11bba'
                )
                img = 'sha256:9e5c2f2edc34351160407ca3416c61855bdf9403c3c5936e0f0be7fc261611b8'
                tool_id = docker('create', '--pull', 'never', '--network', 'none', '--label', label, img)
                require(re.fullmatch(r'[a-f0-9]{64}', tool_id) is not None)
                try:
                    row = json.loads(docker('inspect', '--type', 'container', tool_id))[0]
                    require(
                        row['Id'] == tool_id
                        and row['Image'] == img
                        and row['Config']['Labels'][LABEL] == project
                        and row['State']['Status'] == 'created'
                    )
                    checked(['docker', 'cp', tool_id + ':/ko-app/cosign', str(path / 'cosign')])
                    require(
                        sha256((path / 'cosign').read_bytes()).hexdigest()
                        == 'a57926e24b07f02b5baf3be81f9a5988e9e45d8a1ca8ca500cdf56d10e69f887'
                    )
                finally:
                    row = json.loads(docker('inspect', '--type', 'container', tool_id))[0]
                    require(
                        row['Id'] == tool_id
                        and row['Config']['Labels'][LABEL] == project
                        and row['State']['Status'] == 'created'
                    )
                    require(docker('rm', tool_id) == tool_id)
                for f in path.iterdir():
                    f.chmod(0o555)
            command[2:2] = [
                '--label',
                label,
                '--mount',
                f'type=bind,source={path},target=/run/kaori/evidence-tools,readonly',
            ]
            result = subprocess.run(
                command, input=json.dumps(packet).encode(), capture_output=True, timeout=330 if registry_only else 195
            )
        # No sensitive stderr/stdout is forwarded.
        markers = [
            line
            for line in result.stdout.decode().splitlines()
            if re.fullmatch(r'ACTUAL_PREPARED_GROUP_[A-Z_]+=PASS(?:; [a-zA-Z0-9. =;]+)?', line)
        ]
        for line in markers:
            print(line, flush=True)
        if result.returncode != 0:
            for line in result.stderr.decode().splitlines():
                if re.fullmatch(r'FIXTURE_REFUSED_AT=[A-Za-z0-9_.:,<>-]+', line):
                    print(line, flush=True)
        require(
            result.returncode == 0
            and len(markers) == (3 if registry_only else 13 if include_publication else 7 if include_decisions else 4)
        )
    finally:
        # Only the generated fixture namespace is checked; if an unknown
        # role remains, preserve it and its state for reconciliation.
        require(not docker('ps', '-aq', '--no-trunc', '--filter', 'label=' + label))
        require(
            not ({release_volume, tools_volume} & set(docker('volume', 'ls', '--format', '{{.Name}}').splitlines()))
        )
        if network is not None:
            rows = json.loads(docker('network', 'inspect', network))
            require(len(rows) == 1 and rows[0]['Id'] == network and rows[0]['Labels'][LABEL] == project)
            docker('network', 'rm', network)
        for name in reversed(made):
            rows = json.loads(docker('volume', 'inspect', name))
            require(len(rows) == 1 and rows[0]['Name'] == name and rows[0]['Labels'][LABEL] == project)
            require(docker('volume', 'rm', name) == name)
        print('ACTUAL_PREPARED_GROUP_FIXTURE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'seed':
            seed()
        elif sys.argv[1] == 'group':
            controller()
        elif sys.argv[1] == 'derive-decisions':
            derive_decisions()
        elif sys.argv[1] == 'derive-publication':
            derive_publication()
        elif sys.argv[1] in ('host', 'host-both', 'host-all', 'host-registry') and len(sys.argv) == 4:
            host(
                sys.argv[2],
                sys.argv[3],
                include_decisions=sys.argv[1] in ('host-both', 'host-all'),
                include_publication=sys.argv[1] in ('host-all', 'host-registry'),
                registry_only=sys.argv[1] == 'host-registry',
            )
        else:
            raise ValueError()
    except Exception as exc:
        import traceback

        frames = traceback.extract_tb(exc.__traceback__)
        print(
            'FIXTURE_REFUSED_AT=' + ','.join(f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in frames),
            file=sys.stderr,
        )
        print('ACTUAL_PREPARED_GROUP=REFUSED', file=sys.stderr)
        raise SystemExit(1) from None
