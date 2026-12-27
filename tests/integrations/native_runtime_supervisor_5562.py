"""Disposable production-shaped decision supervisor for #5562 native QA.

Fixture-only state/keys, reviewed source and pinned cached role images. The
actual controller, role mounts, producer supervisor, per-challenge current
binding and decision writer are exercised. External observer/registry input
and the persisted database transport relay remain explicit fixture seams.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import sys
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4


def require(ok):
    if not ok:
        raise ValueError('Disposable production supervisor refused')


def packet(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode('ascii')


def read_packet():
    line = sys.stdin.buffer.readline(262145)
    require(0 < len(line) <= 262144 and line.endswith(b'\n'))
    value = json.loads(line)
    require(type(value) is dict and packet(value) + b'\n' == line)
    return value


def emit(prefix, data):
    print(prefix + packet(data).decode('ascii'), flush=True)


def new_file(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def seed(args):
    from cryptography.hazmat.primitives import serialization

    from scripts.devcontainer.provision_native_startup import (
        plan_runtime_authority_enrollment,
        plan_worker_custody_enrollment,
    )
    from scripts.devcontainer.worker_authority_principals import parse_appointment
    from scripts.worker_custody_recovery import RUNTIME_SCHEMA, SCHEMA, canonical, parse_intake

    appointment = bytes.fromhex(read_packet()['appointment'])
    p = parse_appointment(appointment)
    material = Path('/fixture-native')
    data = json.loads((material / 'public/metadata.json').read_text())
    state, remote = Path('/fixture-state'), Path('/review-source')
    require(os.geteuid() == 0 and not list(state.iterdir()) and not list(remote.iterdir()))
    require(args.project == p.project == data['project'] and p.cluster == data['cluster'])
    require(p.review_root.hex() == data['pins']['review'] and p.runtime_root.hex() == data['pins']['measurement'])
    require(p.review_identity_ref == data['workload_pins']['review'])
    require(p.measurement_identity_ref == data['workload_pins']['measurement'])
    root = state / args.project
    root.mkdir(mode=0o700)
    now = datetime.now(UTC)
    for relative, purposes, schema, factory, output_schema in (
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
        public = {purpose: (material / 'public' / (purpose + '.pub')).read_bytes() for purpose in purposes}
        parsed = {purpose: serialization.load_pem_public_key(raw) for purpose, raw in public.items()}
        plan = factory(project=p.project, cluster_id=p.cluster, **{k + '_key': v for k, v in parsed.items()})
        for purpose, key in parsed.items():
            ref = sha256(
                key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            ).hexdigest()
            require(ref == data['workload_pins'][purpose])
        intake = canonical(
            {
                'schema': schema,
                'project': p.project,
                'cluster': p.cluster,
                'source': p.source_revision,
                'image': args.image,
                'issued_at': now.isoformat(),
                'expires_at': (now + timedelta(minutes=15)).isoformat(),
                'plan_fingerprint': plan.fingerprint,
                **{k + '_public_key': v.decode('ascii') for k, v in public.items()},
            }
        )
        parse_intake(
            intake,
            project=p.project,
            cluster=p.cluster,
            source=p.source_revision,
            image=args.image,
            now=now,
            runtime=(schema == RUNTIME_SCHEMA),
        )
        handoff = canonical(
            {
                'schema': output_schema,
                'project': p.project,
                'cluster': p.cluster,
                'source': p.source_revision,
                'image': args.image,
                'plan_fingerprint': plan.fingerprint,
                'intake_sha256': sha256(intake).hexdigest(),
                'pins': {purpose: data['pins'][purpose] for purpose in purposes},
            }
        )
        new_file(root / relative / 'intake.json', intake)
        new_file(root / relative / 'output/public-pins.json', handoff)
        for purpose in purposes:
            new_file(
                root / relative / 'identities' / (purpose + '.pem'),
                (material / 'identities' / (purpose + '.pem')).read_bytes(),
            )
    new_file(root / 'worker-deployment-principals/registration/appointment.json', appointment)
    for role in ('reviewer', 'observer'):
        key = Path('/fixture-' + role + '.pem').read_bytes()
        loaded = serialization.load_pem_private_key(key, password=None)
        require(loaded.public_key().public_bytes_raw() == getattr(p, role + '_key'))
        new_file(root / 'worker-deployment-principals' / role / 'identity.pem', key)
    new_file(root / 'public-ca.crt', (material / 'tls/server.crt').read_bytes())
    new_file(root / 'ca/ca.crt', (material / 'tls/server.crt').read_bytes())
    new_file(root / 'installed-source', p.source_revision.encode('ascii') + b'\n')
    new_file(root / 'cluster-id', p.cluster.encode('ascii') + b'\n')
    new_file(root / 'native-local-recovery-verified', f'{p.source_revision} {p.cluster}\n'.encode('ascii'))
    new_file(root / 'startup/postgresql-runtime.json', b'{"version":1}')
    new_file(root / 'lifecycle.lock', b'')
    new_file(state / 'lifecycle.lock', b'')
    for path in state.rglob('*'):
        os.chown(path, 1000, 1000, follow_symlinks=False)
        path.chmod(0o700 if path.is_dir() else 0o600)
    shutil.copytree('/fixture-reviewed-source', remote, dirs_exist_ok=True, symlinks=True)
    os.chown(remote, 1000, 1000, follow_symlinks=False)
    for path in remote.rglob('*'):
        os.chown(path, 1000, 1000, follow_symlinks=False)
    print('FIXTURE_SUPERVISOR_STATE_SEEDED', flush=True)


def measure_in_supervisor(
    controller, pool, request, *, observer_nonce, statement_nonce, delivery_nonce, role_transport=None
):
    """Mirror the live typed measurement chain using real fixed producer roles.

    Only the external public registry witness is fixture-generated. The actual
    cached EE/worker, observed Docker transcript, observer proof, reviewer,
    native custody and guarded writer are all verified by production code.
    The parent DB remains its explicitly scoped persisted fixture relay.
    """
    from cryptography.hazmat.primitives import serialization

    from app.bootstrap.worker_authority_ledger_operator import decode_bound_ledger
    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer import portable_docker
    from scripts.devcontainer import worker_authority_observation as obs
    from scripts.devcontainer.preflight_refusal_stage import RefusalStage, refusal_stage, timing_stage
    from scripts.devcontainer.worker_evidence_launcher import _read_guarded_inputs
    from scripts.devcontainer.worker_evidence_producer import encode_result, prove_qualification

    p = controller.appointment
    require(set(request) == {'kind', 'wire', 'nonce'} and request['kind'] == 'measure')
    wire, ledger_nonce = request['wire'], request['nonce']
    ledger = decode_bound_ledger(bytes.fromhex(wire), appointment=p, nonce=ledger_nonce, now=datetime.now(UTC))
    require(ledger is not None)
    release = obs.read_worker_release(portable_docker.ROOT)
    ee_release = obs.selected_ee_release()
    require(ledger.intent.ee_digest == ee_release.manifest_digest and ee_release != release)

    def current():
        require(controller.current())

    current()
    require(obs.observe_local_worker(p.project, release) is not None)
    obs._inspect_selected_ee(ee_release)
    # Fixture-only external registry witness; keys are ephemeral non-production
    # test material. Actual observer/reviewer/custody never get this private key.
    key = serialization.load_pem_private_key(Path('/fixture-provenance.pem').read_bytes(), password=None)
    stamp = datetime.now(UTC)
    worker_nonce, ee_nonce = uuid4().hex * 2, uuid4().hex * 2
    registry = {}
    for name, artifact, challenge in (('worker', release, worker_nonce), ('ee', ee_release, ee_nonce)):
        value = obs.VerifiedRegistryWorker(
            artifact,
            sha256(
                canonical_statement({'fixture': p.project, 'reference': artifact.reference, 'kind': name})
            ).hexdigest(),
            stamp,
            stamp + timedelta(minutes=5),
        )
        proof = prove_qualification(p, key, role='provenance', value=value, nonce=challenge, now=datetime.now(UTC))
        registry[name] = encode_result(proof, value).hex()
    del key
    common = {
        'wire': wire,
        'ledger_nonce': ledger_nonce,
        'worker_nonce': worker_nonce,
        'ee_nonce': ee_nonce,
        'observer_nonce': observer_nonce,
    }
    scope = {
        'selected_digest': ledger.intent.ee_digest,
        'request_fingerprint': ledger.request['request_fingerprint'],
        'acknowledgement_fingerprint': ledger.acknowledgement['acknowledgement_fingerprint'],
        'acknowledged_at': datetime.fromisoformat(ledger.acknowledgement['acknowledged_at']),
        'expires_at': ledger.expires_at,
    }

    def read_ledger():
        if role_transport is not None:
            return role_transport.collect(measurement_deadline)
        emit('SUPERVISOR_LEDGER_REQUEST=', {'kind': 'read-ledger'})
        value = read_packet()
        require(set(value) == {'state', 'wire', 'nonce'} and value['state'] == 'current')
        latest = decode_bound_ledger(
            bytes.fromhex(value['wire']), appointment=p, nonce=value['nonce'], now=datetime.now(UTC)
        )
        require(latest == ledger)
        return value

    with (
        timing_stage(RefusalStage.PAIRED_OBSERVATION, enabled=True),
        refusal_stage(RefusalStage.PAIRED_OBSERVATION, enabled=True),
    ):
        capture = obs.capture_paired_observer(p.project, release, value, scope=scope)
    registry_deadline = min(
        datetime.fromisoformat(
            json.loads(bytes.fromhex(json.loads(bytes.fromhex(registry[k]))['proof']['statement']))['expires_at']
        )
        for k in ('worker', 'ee')
    )
    measurement_deadline = min(
        ledger.expires_at,
        value.expires_at,
        registry_deadline,
        datetime.fromisoformat(capture['finished']) + timedelta(seconds=60),
    )

    def phase(stage):
        from contextlib import ExitStack

        stack = ExitStack()
        stack.enter_context(timing_stage(stage, deadline=measurement_deadline, enabled=True))
        stack.enter_context(refusal_stage(stage, enabled=True))
        return stack

    def measured(role, body):
        return pool.run(role, packet(body), measurement_deadline)

    with phase(RefusalStage.OBSERVER_PROOF):
        pair = measured('measurement-observer', {**common, 'registry': registry, 'capture': capture})
    with phase(RefusalStage.LEDGER_REFRESH):
        fresh = read_ledger()
        require(
            {k: v for k, v in json.loads(bytes.fromhex(fresh['wire'])).items() if k != 'nonce'}
            == {k: v for k, v in json.loads(bytes.fromhex(wire)).items() if k != 'nonce'}
        )
    evidence = {
        **common,
        'registry': registry,
        'observer': pair.hex(),
        'statement_nonce': statement_nonce,
        'delivery_nonce': delivery_nonce,
    }
    with phase(RefusalStage.MEASUREMENT_REVIEWER):
        evidence.update(json.loads(measured('measurement-reviewer', evidence)))
    current()
    with phase(RefusalStage.MEASUREMENT_CUSTODY):
        evidence.update(json.loads(measured('measurement-custody', evidence)))
    payload = json.loads(bytes.fromhex(evidence['statement']))
    measurement_deadline = min(measurement_deadline, datetime.fromisoformat(payload['expires_at']))
    current()

    def refresh():
        fresh, snapshot = _read_guarded_inputs(
            current,
            read_ledger,
            lambda: obs.capture_paired_observer(p.project, release, value, scope=scope),
            measurement_deadline,
        )
        return {'wire': fresh['wire'], 'ledger_nonce': fresh['nonce'], 'capture': snapshot}

    with phase(RefusalStage.MEASUREMENT_WRITER):
        pool.writer(
            'measurement-writer',
            packet(evidence),
            refresh,
            measurement_deadline,
            success=b'CURRENT_MEASUREMENT_DELIVERY=PASS; signed evidence only; no runtime or execution authority',
        )
    current()
    emit(
        'SUPERVISOR_MEASUREMENT=',
        {
            'statement': evidence['statement'],
            'signature': evidence['signature'],
            'deadline': measurement_deadline.isoformat(),
        },
    )
    print('FIXTURE_ACTUAL_MEASUREMENT_WRITER=PASS', flush=True)


def run(args):
    from app.bootstrap.result_transaction_operator import LaunchIdentity
    from app.bootstrap.runtime_decision_operator import encode_projection
    from scripts.devcontainer import portable_docker, runtime_decision_launcher
    from scripts.devcontainer import portable_worker_custody_setup as custody
    from scripts.devcontainer import worker_authority_observation as obs
    from scripts.devcontainer.result_controller_attempt import read_current_projection
    from scripts.devcontainer.result_controller_binding import prepare_result_controller_binding
    from scripts.devcontainer.worker_producer_prewarm import FixedProducerPool
    from scripts.devcontainer.worker_result_identity import prepare_identity_volume, remove_identity_volume
    from scripts.devcontainer.worker_result_network import _docker, _inspect

    require(os.geteuid() == 1000)
    state = Path('/fixture-state')
    # Fixture-only substitution: exact attached candidate code; accepted clean
    # Git baseline read from a separate RO mount. Real original state is absent.
    portable_docker.PARENT = state
    portable_docker.ROOT = Path('/fixture-git')
    custody.ROOT = portable_docker.ROOT
    custody.PARENT = state
    custody.VOLUME = args.state_volume
    runtime_decision_launcher.ROOT = portable_docker.ROOT
    os.environ.update(KAORI_PORTABLE_PROJECT=args.project, KAORI_PORTABLE_SOURCE=args.checkout, GIT_OPTIONAL_LOCKS='0')
    for number, path in ((8, state / 'lifecycle.lock'), (9, state / args.project / 'lifecycle.lock')):
        require(not Path(f'/proc/self/fd/{number}').exists())
        opened = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        fcntl.flock(opened, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if opened != number:
            os.dup2(opened, number)
            os.close(opened)
    for name in (args.state_volume, args.project + '-remote-review-source'):
        row = json.loads(_docker('volume', 'inspect', name))[0]
        require(row['Name'] == name and row['Labels']['org.kaori.qa.temporary'] == args.project)
    workspace = _inspect(args.workspace)
    require(workspace['Config']['Labels']['com.docker.compose.project'] == args.project)
    require(workspace['Config']['Labels']['org.kaori.qa.temporary'] == args.project)
    controller = prepare_result_controller_binding(args.project, args.connection)
    launch = LaunchIdentity(str(uuid4()), uuid4().hex * 2, args.workspace)
    prepared_volume = False
    pool = None
    role_transport = None
    try:
        prepare_identity_volume(args.project, launch.launch_nonce, args.image, Path('/workspace/kaori'))
        prepared_volume = True
        observer_nonce, statement_nonce, delivery_nonce = (uuid4().hex * 2 for _ in range(3))
        pool = FixedProducerPool(
            controller.transport, launch, observer_nonce, statement_nonce, delivery_nonce, current=controller.current
        )
        started = time.monotonic()
        pool.prepare()
        print('FIXTURE_ROLE_PREWARM_STAGE=producer-pool-ready', flush=True)
        if args.role_public_volume:
            from dataclasses import asdict

            from tests.integrations.native_fixture_role_transport_5562 import SeparateFixtureRoles

            print('FIXTURE_ROLE_PREWARM_STAGE=separate-role-constructor', flush=True)
            role_transport = SeparateFixtureRoles(controller, launch, args.workspace, args.role_public_volume)
            role_transport.prepare()
        release = obs.read_worker_release(portable_docker.ROOT)
        observed = obs.observe_local_worker(args.project, release)
        require(observed is not None)
        emit(
            'SUPERVISOR_READY=',
            {
                'roles': len(pool.ready),
                'worker_identity': observed.worker_identity,
                'runtime_identity': observed.runtime_id,
                'launch_nonce': launch.launch_nonce,
                **({'role_launch': asdict(launch)} if role_transport is not None else {}),
                'elapsed_ms': int((time.monotonic() - started) * 1000),
            },
        )
        print('SUPERVISOR_FIXTURE_STAGE=waiting-measurement', flush=True)
        request = read_packet()
        if request.get('kind') == 'measure':
            if role_transport is not None:
                role_transport.bind_initial(request['wire'], request['nonce'])
            measure_in_supervisor(
                controller,
                pool,
                request,
                observer_nonce=observer_nonce,
                statement_nonce=statement_nonce,
                delivery_nonce=delivery_nonce,
                role_transport=role_transport,
            )
            request = read_packet()
        print('SUPERVISOR_FIXTURE_STAGE=measurement-received', flush=True)
        measurement = request['measurement']
        deadline = datetime.fromisoformat(request['deadline'])
        require(datetime.now(UTC) < deadline <= datetime.now(UTC) + timedelta(seconds=60))
        selector = json.loads(bytes.fromhex(measurement['statement']))['selector']
        require(
            selector['worker_identity'] == observed.worker_identity
            and selector['runtime_identity'] == observed.runtime_id
        )

        def current():
            require(controller.current())

        def reader(scope):
            if role_transport is not None:
                return role_transport.collect(deadline, decision=scope)
            emit('SUPERVISOR_PROJECTION_REQUEST=', {'scope': scope})
            value = read_packet()
            require(set(value) == {'nonce', 'wire', 'state'} and value['state'] == 'current')
            return value

        print('SUPERVISOR_FIXTURE_STAGE=decision-supervisor-enter', flush=True)
        scope = runtime_decision_launcher.deliver_runtime_decisions(
            project=args.project,
            cluster=controller.appointment.cluster,
            head=controller.transport.source,
            image=args.image,
            connection_id=args.connection,
            measurement=measurement,
            current=current,
            ledger_reader=reader,
            producer_pool=pool,
            deadline=deadline,
        )
        print('SUPERVISOR_FIXTURE_STAGE=final-projection-enter', flush=True)
        from scripts.devcontainer.preflight_refusal_stage import RefusalStage, timing_stage
        from scripts.devcontainer.worker_evidence_launcher import _final_projection_and_teardown

        closure_ms = 0

        def close():
            nonlocal closure_ms
            started = time.monotonic()
            with timing_stage(RefusalStage.PRODUCER_TEARDOWN, enabled=True):
                result = pool.close()
            closure_ms = int((time.monotonic() - started) * 1000)
            return result

        def project():
            with timing_stage(RefusalStage.PROJECTION_READ, deadline=deadline, enabled=True):
                return read_current_projection(controller, scope, reader=reader)

        value = _final_projection_and_teardown(current, project, close, deadline)
        require(value is not None)
        emit(
            'SUPERVISOR_DECISIONS=',
            {
                'wire': encode_projection(value).hex(),
                'nonce': value.nonce,
                'teardown_ms': closure_ms,
                **({'role_reads': role_transport.projections} if role_transport is not None else {}),
            },
        )
        # Keep the actual fresh scope probe and exact deployment binding alive
        # through the remaining fixture parent stages.
        while True:
            request = read_packet()
            if request == {'kind': 'close'}:
                break
            if request == {'kind': 'current'}:
                emit('SUPERVISOR_CURRENT=', {'current': controller.current()})
                continue
            require(role_transport is not None and not role_transport.closed)
            kind = request.pop('kind')
            if kind == 'role-bind':
                result = role_transport.bind_activation(request)
            elif kind == 'owner-call':
                result = role_transport.call_owner(request)
            elif kind == 'fresh-context':
                result = role_transport.context(request)
            elif kind == 'reviewer-call':
                result = role_transport.reviewer(request)
            elif kind == 'deliver-key':
                result = role_transport.deliver_key(request)
            elif kind == 'role-close':
                require(request == {})
                result = {'closed': role_transport.close()}
                require(result['closed'])
            else:
                raise ValueError('Unexpected fixture role operation')
            emit('SUPERVISOR_ROLE_RESULT=', result)
    finally:
        if pool is not None and not pool.closed:
            require(pool.close())
        if role_transport is not None and not role_transport.closed:
            require(role_transport.close())
        if prepared_volume:
            remove_identity_volume(args.project, launch.launch_nonce)
        require(controller.close())
    print('FIXTURE_SUPERVISOR_CLEANED', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('seed', 'run'))
    for name in ('project', 'image', 'appointment', 'checkout', 'state-volume', 'workspace'):
        parser.add_argument('--' + name)
    parser.add_argument('--connection', type=int)
    parser.add_argument('--role-public-volume')
    args = parser.parse_args()
    if args.mode == 'seed':
        seed(args)
    else:
        run(args)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Fixed class only; never raw errors, role payloads or credentials.
        print('SUPERVISOR_FIXTURE_EXCEPTION=' + type(exc).__name__, flush=True)
        raise SystemExit('DISPOSABLE_PRODUCTION_SUPERVISOR_REFUSED') from None
