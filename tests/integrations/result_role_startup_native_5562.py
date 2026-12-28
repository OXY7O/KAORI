"""Native production role startup fixture: no live database, provider or credentials.

Creates a unique disposable volume and network with a synthetic public custody
handoff, private independent role key, and structurally valid inert DB envelope.
Runs the actual fixed prewarmed reviewer and DB-only owner entrypoints with
their exact production mount/identity contract, except the isolated state volume.
No database transaction or remote access is authorized by this fixture.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4


def docker(*args: str, data: bytes | None = None) -> bytes:
    result = subprocess.run(['docker', *args], input=data, capture_output=True, timeout=40, check=False)
    if result.returncode:
        raise ValueError('Disposable role fixture operation refused: ' + args[0])
    return result.stdout.strip()


def generate(project: str, image: str):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app.security.runtime_connection_contract import DATABASE_SCHEMA
    from scripts.devcontainer.provision_native_startup import (
        plan_runtime_authority_enrollment,
        plan_worker_custody_enrollment,
    )
    from scripts.devcontainer.worker_authority_principals import _encode
    from scripts.worker_custody_recovery import RUNTIME_SCHEMA, SCHEMA, canonical, parse_intake
    from tests.unit.test_worker_authority_principals_6460 import fixture

    p, keys = fixture()
    source = p.source_revision
    now = datetime.now(UTC)
    native_keys = [rsa.generate_private_key(public_exponent=65537, key_size=3072) for _ in range(2)]
    publics = [key.public_key() for key in native_keys]
    plan = plan_worker_custody_enrollment(
        project=project, cluster_id=p.cluster, review_key=publics[0], measurement_key=publics[1]
    )
    refs = [
        sha256(k.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
        for k in publics
    ]
    p = replace(p, project=project, review_identity_ref=refs[0], measurement_identity_ref=refs[1])
    intake = canonical(
        {
            'schema': SCHEMA,
            'project': project,
            'cluster': p.cluster,
            'source': source,
            'image': image,
            'issued_at': now.isoformat(),
            'expires_at': (now + timedelta(minutes=15)).isoformat(),
            'plan_fingerprint': plan.fingerprint,
            **{
                name + '_public_key': key.public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                ).decode('ascii')
                for name, key in zip(('review', 'measurement'), publics, strict=True)
            },
        }
    )
    parse_intake(intake, project=project, cluster=p.cluster, source=source, image=image, now=now)
    handoff = canonical(
        {
            'schema': 'kaori.worker_custody.local_provision.readback.v1',
            'project': project,
            'cluster': p.cluster,
            'source': source,
            'image': image,
            'plan_fingerprint': plan.fingerprint,
            'intake_sha256': sha256(intake).hexdigest(),
            'pins': {'review': p.review_root.hex(), 'measurement': p.runtime_root.hex()},
        }
    )
    runtime_keys = [rsa.generate_private_key(public_exponent=65537, key_size=3072) for _ in range(2)]
    runtime_publics = [key.public_key() for key in runtime_keys]
    runtime_plan = plan_runtime_authority_enrollment(
        project=project, cluster_id=p.cluster, admission_key=runtime_publics[0], transition_key=runtime_publics[1]
    )
    runtime_intake = canonical(
        {
            'schema': RUNTIME_SCHEMA,
            'project': project,
            'cluster': p.cluster,
            'source': source,
            'image': image,
            'issued_at': now.isoformat(),
            'expires_at': (now + timedelta(minutes=15)).isoformat(),
            'plan_fingerprint': runtime_plan.fingerprint,
            **{
                name + '_public_key': key.public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                ).decode('ascii')
                for name, key in zip(('admission', 'transition'), runtime_publics, strict=True)
            },
        }
    )
    parse_intake(runtime_intake, project=project, cluster=p.cluster, source=source, image=image, now=now, runtime=True)
    runtime_handoff = canonical(
        {
            'schema': 'kaori.runtime_authority.local_provision.readback.v1',
            'project': project,
            'cluster': p.cluster,
            'source': source,
            'image': image,
            'plan_fingerprint': runtime_plan.fingerprint,
            'intake_sha256': sha256(runtime_intake).hexdigest(),
            'pins': {'admission': 'e' * 64, 'transition': 'f' * 64},
        }
    )
    root = Path('/fixture') / project
    values = {
        'worker-custody-provision/intake.json': intake,
        'worker-custody-provision/output/public-pins.json': handoff,
        'worker-deployment-principals/registration/appointment.json': _encode(p),
        'runtime-authority-provision/intake.json': runtime_intake,
        'runtime-authority-provision/output/public-pins.json': runtime_handoff,
        **{
            'runtime-authority-provision/identities/' + name + '.pem': key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
            for name, key in zip(('admission', 'transition'), runtime_keys, strict=True)
        },
        'worker-deployment-principals/observer/identity.pem': keys['observer'].private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        'worker-custody-provision/identities/measurement.pem': native_keys[1].private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        'worker-deployment-principals/reviewer/identity.pem': keys['reviewer'].private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        'startup/postgresql-runtime.json': canonical(
            {
                'version': 1,
                'material': {
                    'schema': DATABASE_SCHEMA,
                    'DATABASE_URL': 'postgresql://kaori_runtime:fixture-inert@db:5432/kaori?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt',
                },
            }
        ),
        'ca/ca.crt': b'inert fixture only',
        'public-ca.crt': b'inert fixture only',
        'ssh-material-broker/identity.pem': b'inert fixture only',
    }
    for name, raw in values.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_bytes(raw)
        path.chmod(0o600)
    print(_encode(p).decode('ascii'))


def orchestrate(
    checkout: str, tool_image: str, image: str, gate_image: str | None = None, *, observer_only: bool = False
):
    from app.bootstrap.result_transaction_operator import LaunchIdentity, OwnerRequest, request_ref, request_wire
    from app.bootstrap.runtime_decision_operator import encode_projection, project_current_decisions
    from scripts.devcontainer import portable_worker_custody_setup as custody
    from scripts.devcontainer.worker_authority_principals import parse_appointment, verify_role_proof
    from scripts.devcontainer.worker_ledger_transport import decode_read_proof
    from scripts.devcontainer.worker_result_key_client import PrewarmedResultKeys
    from scripts.devcontainer.worker_result_role_client import PrewarmedLedger
    from scripts.devcontainer.worker_result_transaction_transport import OwnerTransportBinding
    from tests.integrations.test_runtime_decision_delivery_5562 import current

    unique = uuid4().hex
    project = 'kaori-dev-fresh-vscode-' + unique[:16]
    state = project + '-fixture-private-state'
    network = project + '_default'
    volumes = [
        state,
        *(
            project + '-' + name
            for name in (
                'issuer-authority',
                'ssh-trust-authority',
                'automation-worker-authority',
                'remote-review-source',
            )
        ),
    ]
    made = []
    net = None
    provider = None
    roles = None
    key_roles = None
    try:
        for name in volumes:
            assert name not in docker('volume', 'ls', '--format', '{{.Name}}').decode().splitlines()
            assert docker('volume', 'create', '--label', 'kaori.fixture=' + unique, name).decode() == name
            made.append(name)
        net = docker(
            'network',
            'create',
            '--internal',
            '--label',
            'kaori.fixture=' + unique,
            '--label',
            'com.docker.compose.project=' + project,
            network,
        ).decode()
        mount = f'type=volume,source={state},target=/fixture,volume-nocopy'
        common = [
            'run',
            '--rm',
            '--pull',
            'never',
            '--network',
            'none',
            '--mount',
            mount,
            '--mount',
            f'type=bind,source={checkout},target=/workspace/kaori,readonly',
            '--workdir',
            '/workspace/kaori',
            '--entrypoint',
            'python',
        ]
        docker(
            *common,
            '--user',
            '0:0',
            tool_image,
            '-B',
            '-c',
            'import os;os.chown("/fixture",1000,1000);os.chmod("/fixture",0o700)',
        )
        raw = docker(
            *common,
            '--user',
            '1000:1000',
            tool_image,
            '-B',
            '-m',
            'tests.integrations.result_role_startup_native_5562',
            'generate',
            project,
            image,
        )
        p = parse_appointment(raw)
        assert p.project == project
        # Only this isolated test process substitutes the fixture-owned volume.
        # Its actual children run the unmodified production module and paths.
        custody.VOLUME = state
        scope = {
            'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
        }
        binding = OwnerTransportBinding(
            project, p.cluster, p.source_revision, p.source_revision, image, checkout, p.connection_id, 1, scope
        )
        if gate_image is not None:
            from scripts.devcontainer import worker_result_launch
            from scripts.devcontainer.result_controller_attempt import prepare_result_attempt
            from scripts.devcontainer.result_controller_binding import ResultControllerBinding
            from scripts.devcontainer.worker_result_network import GateBinding, ResultNetworkGate

            # Fixture-only volume substitution; actual production children
            # see their exact documented protected destinations, never live state.
            worker_result_launch.VOLUME = state
            provider = docker(
                'run',
                '-d',
                '--pull',
                'never',
                '--network',
                net,
                '--label',
                'kaori.fixture=' + unique,
                '--label',
                'com.docker.compose.project=' + project,
                '--label',
                'com.docker.compose.service=secret-store',
                '--cap-drop',
                'ALL',
                '--user',
                '1000:1000',
                '--log-driver',
                'none',
                '--entrypoint',
                'python',
                image,
                '-B',
                '-c',
                'import time;time.sleep(120)',
            ).decode()
            row = json.loads(docker('inspect', provider))[0]
            addr = row['NetworkSettings']['Networks'][network]['IPAddress']
            g = GateBinding(project, net, provider, addr, gate_image, uuid4().hex * 2)
            controller = ResultControllerBinding(p, binding, lambda: True)
            started = time.monotonic()
            with ResultNetworkGate(g) as gate:
                attempt = prepare_result_attempt(controller, gate, task_id=str(uuid4()), broker_pin='b' * 64)
                warm = time.monotonic() - started
                assert set(attempt.observers.clients) == {'activation', 'cessation'}
                assert not attempt.observers.used
                calls = []
                completed = False

                def absent():
                    nonlocal completed
                    calls.append(True)
                    if not observer_only:
                        from app.bootstrap.runtime_decision_operator import decision_read_ref
                        from app.bootstrap.worker_authority_ledger_operator import _wire, ledger_read_ref
                        from app.common.credential_version_proof import canonical_statement
                        from scripts.devcontainer.worker_producer_prewarm import FixedProducerPool

                        pool = FixedProducerPool(
                            binding,
                            attempt.launch,
                            uuid4().hex * 2,
                            uuid4().hex * 2,
                            uuid4().hex * 2,
                            current=lambda: True,
                        )
                        started = time.monotonic()
                        pool.prepare()
                        assert len(pool.ready) == 8 and not pool.used
                        warm_producers = time.monotonic() - started
                        assert pool.close()
                        print(
                            f'NATIVE_FIXED_PRODUCERS_PREWARM=PASS; eight exact existing roles ready in {warm_producers:.3f}s; zero inputs/signatures; exact teardown',
                            flush=True,
                        )
                        _, _, ledger, _, _, scope, now, _ = getattr(current, '__wrapped__')()
                        nonce = uuid4().hex * 2
                        attempt.ledger.bind_predecessor(p, _wire(ledger, p, nonce), nonce)
                        deadline = min(ledger.expires_at, datetime.now(UTC) + timedelta(seconds=40))
                        started = time.monotonic()
                        for operation, action, ref, packet in (
                            (
                                'ledger-prove',
                                'read-ledger',
                                ledger_read_ref(p),
                                {'request_fingerprint': scope['request_fingerprint']},
                            ),
                            ('decision-prove', 'read-decisions', decision_read_ref(p, scope), {'scope': scope}),
                        ):
                            nonce = uuid4().hex * 2
                            proof = decode_read_proof(
                                attempt.ledger.clients['reviewer'].call(
                                    operation, nonce, canonical_statement(packet), deadline
                                ),
                                expected_nonce=nonce,
                            )
                            assert proof is not None and verify_role_proof(
                                p,
                                proof.statement,
                                proof.signature,
                                role='reviewer',
                                operation=action,
                                content_ref=ref,
                                nonce=nonce,
                                now=datetime.now(UTC),
                            )
                        print(
                            f'NATIVE_PREACTIVATION_REVIEWER=PASS; bind predecessor + two exact real proofs; proof exchanges={time.monotonic() - started:.3f}s; inert database, no activation',
                            flush=True,
                        )
                    # Exact actual closed worker, native isolated observer and
                    # synthetic signed projection. No owner write or remote access.
                    from scripts.devcontainer.worker_result_connected import observe_transport
                    from scripts.devcontainer.worker_result_observer import capture_created

                    _, _, ledger, prep, review, scope, now, _ = getattr(current, '__wrapped__')()
                    projection = project_current_decisions(
                        p, ledger, prep, review, scope, nonce=uuid4().hex * 2, now=now
                    )
                    assert projection is not None, 'synthetic observer projection refused'
                    raw = request_wire(
                        OwnerRequest('activate', attempt.launch, projection.scope, encode_projection(projection))
                    )
                    capture = capture_created(attempt.worker)
                    # The native observer is intentionally unmodified and expects
                    # the canonical private-volume name, while this fixture uses
                    # a distinct synthetic volume. Only the fixture capture is
                    # translated; no real volume is mounted by the test.
                    from scripts.devcontainer.portable_docker import VOLUME as canonical_volume

                    for item in capture['worker_row']['HostConfig']['Mounts']:
                        if item.get('Source') == state:
                            item['Source'] = canonical_volume
                    for item in capture['worker_row']['Mounts']:
                        if item.get('Name') == state:
                            item['Name'] = canonical_volume
                    started = time.monotonic()
                    proof = observe_transport(
                        p,
                        binding,
                        raw,
                        capture,
                        broker_pin='b' * 64,
                        gate_image=gate.binding.image,
                        current=lambda: True,
                        observers=attempt.observers,
                    )
                    assert proof is not None, 'synthetic native observer proof refused'
                    elapsed = time.monotonic() - started
                    assert elapsed < 10 and attempt.observers.used == {'activation'}
                    assert (
                        observe_transport(
                            p,
                            binding,
                            raw,
                            capture,
                            broker_pin='b' * 64,
                            gate_image=gate.binding.image,
                            current=lambda: True,
                            observers=attempt.observers,
                        )
                        is None
                    )
                    print(
                        f'NATIVE_PREWARMED_RESULT_OBSERVER=PASS; proof={elapsed:.3f}s; one-shot; repeat refused; fixture only',
                        flush=True,
                    )
                    completed = True
                    return None

                def diagnosed_absent():
                    try:
                        return absent()
                    except Exception:
                        import traceback

                        traceback.print_exc()
                        raise

                outcome = attempt.execute(diagnosed_absent)
                assert completed and outcome.status == 'refused' and calls == [True] and gate.identifier is None
                assert attempt.execute(absent).status == 'refused' and calls == [True]
                assert not docker(
                    'ps', '-aq', '--filter', 'label=kaori.result.launch-nonce=' + attempt.launch.launch_nonce
                )
                from scripts.devcontainer.worker_result_identity import identity_volume_name

                assert (
                    identity_volume_name(project, attempt.launch.launch_nonce)
                    not in docker('volume', 'ls', '--format', '{{.Name}}').decode().splitlines()
                )
            print(
                f'NATIVE_PREPARED_ATTEMPT=PASS; closed worker and six ready roles in {warm:.3f}s; absent projection denied; all exact attempt resources retired; no DB/SSH; isolated fixture proof only',
                flush=True,
            )
            return
        launch = LaunchIdentity(str(uuid4()), uuid4().hex * 2, 'a' * 64)
        roles = PrewarmedLedger(binding, launch, current=lambda: True)
        start = time.monotonic()
        roles.prepare()
        warm = time.monotonic() - start
        assert set(roles.clients) == {'reviewer', 'owner'}
        key_roles = PrewarmedResultKeys(binding, launch, current=lambda: True)
        key_start = time.monotonic()
        key_roles.prepare()
        key_warm = time.monotonic() - key_start
        assert set(key_roles.clients) == {'custody', 'writer'} and not any(
            client.used for client in key_roles.clients.values()
        )
        print(
            f'NATIVE_GUARDED_KEY_ROLE_STARTUP=PASS; prewarm={key_warm:.3f}s; inert provider; no request or signature',
            flush=True,
        )
        _, _, ledger, prep, review, scope, now, _ = getattr(current, '__wrapped__')()
        projection = project_current_decisions(p, ledger, prep, review, scope, nonce=uuid4().hex * 2, now=now)
        assert projection is not None
        request = OwnerRequest('activate', launch, projection.scope, encode_projection(projection))
        start = time.monotonic()
        roles.bind(request_wire(request), projection.expires_at)
        nonce = uuid4().hex * 2
        proof = decode_read_proof(
            roles.call('owner-prove', nonce, request_wire(request), projection.expires_at),
            expected_nonce=nonce,
        )
        assert proof is not None and verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation='authorize-result-transaction',
            content_ref=request_ref(p, request),
            nonce=nonce,
            now=datetime.now(UTC),
        )
        elapsed = time.monotonic() - start
        assert key_roles.close()
        key_roles = None
        assert roles.close()
        roles = None
        assert not docker('ps', '-aq', '--filter', 'label=kaori.result.launch-nonce=' + launch.launch_nonce)
        print(
            f'NATIVE_PRODUCTION_ROLE_PAIR=PASS; prewarm={warm:.3f}s; bind+proof={elapsed:.3f}s; inert DB envelope, isolated fixture only'
        )
    finally:
        if key_roles is not None and not key_roles.closed:
            assert key_roles.close()
        if roles is not None and not roles.closed:
            assert roles.close()
        if provider is not None:
            assert json.loads(docker('inspect', provider))[0]['Config']['Labels']['kaori.fixture'] == unique
            assert docker('rm', '-f', provider).decode() == provider
        if net:
            docker('network', 'rm', net)
        for name in reversed(made):
            assert docker('volume', 'inspect', '--format', '{{index .Labels "kaori.fixture"}}', name).decode() == unique
            docker('volume', 'rm', name)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('generate', 'host'))
    parser.add_argument('target')
    parser.add_argument('image')
    parser.add_argument('--tool-image')
    parser.add_argument('--gate-image')
    parser.add_argument('--observer-only', action='store_true')
    args = parser.parse_args()
    if args.mode == 'generate':
        generate(args.target, args.image)
    else:
        assert args.tool_image
        orchestrate(args.target, args.tool_image, args.image, args.gate_image, observer_only=args.observer_only)


if __name__ == '__main__':
    main()
