"""Protected qualification launcher: no role key co-mounted with Docker or DB."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from app.bootstrap.result_transaction_operator import OwnerOutcome
    from app.bootstrap.runtime_decision_operator import DecisionProjection
    from scripts.devcontainer.result_controller_attempt import PreparedResultAttempt

from scripts.devcontainer import worker_authority_observation as obs
from scripts.devcontainer.portable_docker import PARENT, PROJECT, ROOT, source_path
from scripts.devcontainer.portable_worker_custody_setup import (
    RELATIVE,
    _binding,
    _docker,
    _git,
    _job,
    _mount,
    _read_private,
    require,
)

_REG = 'worker-deployment-principals'
_TOOLS = '/run/kaori/evidence-tools'
_MAX = 2 * 1024 * 1024
_MAX_PUBLIC_INPUT = 32 * 1024 * 1024 + 4096


class ProducerJobScope(TypedDict):
    project: str
    cluster: str
    source: str
    image: str
    checkout: str
    connection_id: int
    nonce: str


def producer_job(
    *,
    project: str,
    cluster: str,
    source: str,
    image: str,
    checkout: str,
    connection_id: int,
    nonce: str,
    role: str,
    tools: str | None,
) -> list[str]:
    _binding(project, cluster, source, image)
    require(
        type(connection_id) is int
        and 0 < connection_id <= 999999999
        and re.fullmatch(r'[a-f0-9]{64}', nonce) is not None
        and role
        in (
            'observer',
            'provenance',
            'verify',
            'measurement-observer',
            'measurement-provenance',
            'measurement-verify',
            'measurement-reviewer',
            'measurement-custody',
            'measurement-writer',
        ),
        'Exact qualification job scope required',
    )
    identity = role.removeprefix('measurement-')
    require((identity == 'provenance') == (tools is not None), 'Only provenance verifier receives public tools')
    args = _job(
        project,
        checkout,
        network='bridge' if identity == 'provenance' else project + '_default' if identity == 'custody' else 'none',
    )
    args += ['--interactive', '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m']
    for n in ('intake.json', 'output/public-pins.json'):
        args += [
            '--mount',
            _mount(project, RELATIVE + '/' + n, '/run/kaori/worker-attachment-input/' + n.rsplit('/', 1)[-1]),
        ]
    args += ['--mount', _mount(project, _REG + '/registration', '/run/kaori/worker-deployment-principals')]
    for file in ('automation-worker-release.json', 'automation-worker-image'):
        args += [
            '--mount',
            f'type=bind,source={source_path(checkout, ".devcontainer/" + file)},target=/workspace/kaori/.devcontainer/{file},readonly',
        ]
    if identity in ('observer', 'provenance', 'reviewer'):
        args += [
            '--mount',
            _mount(project, _REG + '/' + identity + '/identity.pem', '/run/kaori/principal-role/identity.pem'),
        ]
    if role in ('measurement-verify', 'measurement-reviewer', 'measurement-custody', 'measurement-writer'):
        args += [
            '--mount',
            f'type=volume,source={project}-remote-review-source,target=/run/kaori/remote-preflight-source,volume-nocopy,readonly',
        ]
    if identity == 'custody':
        args += [
            '--mount',
            _mount(project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
            '--mount',
            _mount(
                project, RELATIVE + '/identities/measurement.pem', '/run/kaori/worker-authority-custody/measurement.pem'
            ),
            '-e',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
            '-e',
            'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
        ]
    if identity == 'writer':
        args[args.index('--user') + 1] = '0:0'
        args += [
            '--cap-add',
            'DAC_OVERRIDE',
            '--mount',
            f'type=volume,source={project}-automation-worker-authority,target=/run/kaori/automation-worker-authority,volume-nocopy',
            '-e',
            'GIT_CONFIG_COUNT=1',
            '-e',
            'GIT_CONFIG_KEY_0=safe.directory',
            '-e',
            'GIT_CONFIG_VALUE_0=/run/kaori/remote-preflight-source',
        ]
    if tools is not None:
        require(tools.startswith('/') and ',' not in tools and '\n' not in tools, 'Exact public tools mount required')
        args += ['--mount', f'type=bind,source={tools},target={_TOOLS},readonly']
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_evidence_producer',
        role,
        project,
        str(connection_id),
        nonce,
    ]


def _read_guarded_inputs[Ledger, Observation](
    current: Callable[[], object],
    read_ledger: Callable[[], Ledger],
    capture_observer: Callable[[], Observation],
    deadline: datetime,
) -> tuple[Ledger, Observation]:
    """Overlap only independent fresh DB and Docker read ports, never proofs.

    One challenge starts both new reads after the existing precheck. Neither
    result is returned without the other and the exact final currentness check
    under the original signed deadline. No caching and no retry.
    """

    def remaining() -> float:
        seconds = (deadline - datetime.now(UTC)).total_seconds()
        require(0 < seconds <= 60, 'Guarded input deadline elapsed')
        return seconds

    remaining()
    require(current() is not False, 'Guarded input context changed')
    remaining()
    with ThreadPoolExecutor(max_workers=2) as pool:
        ledger = pool.submit(read_ledger)
        observation = pool.submit(capture_observer)
        try:
            values = (ledger.result(timeout=remaining()), observation.result(timeout=remaining()))
        except TimeoutError as exc:
            raise ValueError('Guarded input deadline elapsed') from exc
    require(current() is not False, 'Guarded input context changed')
    remaining()
    return values


def _final_projection_and_teardown[Projection](
    current: Callable[[], object],
    read_projection: Callable[[], Projection],
    close_producers: Callable[[], bool],
    deadline: datetime,
) -> Projection:
    """Independent post-publication read and exact producer retirement.

    The guarded writer has already returned its verified terminal receipt.
    The fresh owner projection uses distinct prewarmed reader roles, not
    any retiring producer. Await both, recheck deployment currentness and
    the original deadline, and never return evidence on uncertain cleanup.
    """
    submitted = False
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            retired = executor.submit(close_producers)
            submitted = True
            try:
                require(datetime.now(UTC) < deadline, 'Final projection deadline elapsed')
                result = read_projection()
            finally:
                require(retired.result() is True, 'Protected producer teardown unverified')
        require(current() is not False, 'Final projection context changed')
        require(datetime.now(UTC) < deadline, 'Final projection deadline elapsed')
        return result
    finally:
        if not submitted:
            require(close_producers() is True, 'Protected producer teardown unverified')


def guarded_writer_process(
    process: subprocess.Popen[bytes], body: bytes, refresh, *, success: bytes, seconds: float
) -> None:
    """One exact protected writer process with bounded original deadline."""
    import select
    import time

    require(0 < seconds <= 60, 'Guarded writer deadline refused')
    deadline = time.monotonic() + seconds
    seen = set()
    stdin, stdout = process.stdin, process.stdout
    assert stdin is not None and stdout is not None
    try:

        def send_line(data: bytes):
            os.set_blocking(stdin.fileno(), False)
            pending = memoryview(data + b'\n')
            while pending:
                remaining = deadline - time.monotonic()
                require(
                    remaining > 0 and bool(select.select([], [stdin], [], max(0, remaining))[1]),
                    'Guarded writer input deadline elapsed',
                )
                try:
                    written = os.write(stdin.fileno(), pending)
                except BlockingIOError:
                    continue
                require(written > 0, 'Guarded writer input refused')
                pending = pending[written:]

        send_line(body)
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            ready, _, _ = select.select([stdout], [], [], max(0, remaining))
            require(bool(ready), 'Guarded writer deadline elapsed')
            line = stdout.readline(8193)
            if line.strip() == success:
                stdin.close()
                require(
                    process.wait(timeout=max(0.1, deadline - time.monotonic())) == 0 and bool(seen),
                    'Guarded writer refused',
                )
                return
            require(0 < len(line) <= 8192, 'Guarded writer protocol refused')
            message = json.loads(line)
            challenge = message.get('challenge')
            require(
                set(message) == {'kind', 'challenge'}
                and message['kind'] == 'verify-current'
                and type(challenge) is str
                and re.fullmatch(r'[a-f0-9]{64}', challenge) is not None
                and challenge not in seen
                and len(seen) < 8,
                'Guarded writer challenge refused',
            )
            seen.add(challenge)
            answer = refresh()
            send_line(
                json.dumps({**answer, 'challenge': challenge}, sort_keys=True, separators=(',', ':')).encode('ascii')
            )
        raise ValueError('Guarded writer deadline elapsed')
    finally:
        if process.poll() is None:
            # EOF lets the existing writer fail and revoke its exact new
            # candidate before disturbing the disposable job.
            if not stdin.closed:
                stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def guarded_writer(
    args: list[str],
    body: bytes,
    refresh,
    *,
    success: bytes = b'CURRENT_MEASUREMENT_DELIVERY=PASS; signed evidence only; no runtime or execution authority',
) -> None:
    with subprocess.Popen(
        ['docker', *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
    ) as process:
        guarded_writer_process(process, body, refresh, success=success, seconds=60)


def execute_prepared_measurement(
    prepare: Callable[[], PreparedResultAttempt],
    produce: Callable[[PreparedResultAttempt], DecisionProjection | None],
    *,
    project: str,
    cluster: str,
    source: str,
    image: str,
    checkout: str,
    connection_id: int,
) -> OwnerOutcome:
    """Internal deployment-owned seam, after registry qualification and before measurement.

    The existing CLI cannot supply the factory. A factory must already own
    deployment admission, canonical locks, gate and exact broker identity.
    Receipt-only delivery remains the default and never invokes this seam.
    """
    from app.bootstrap.result_transaction_operator import OwnerOutcome

    prepared = prepare()
    controller = prepared.controller
    b = controller.transport
    if (b.project, b.cluster, b.source, b.image, b.checkout, b.connection_id) != (
        project,
        cluster,
        source,
        image,
        checkout,
        connection_id,
    ) or not controller.current():
        return OwnerOutcome('refused' if prepared.abandon() else 'teardown-unverified')
    return prepared.execute(lambda: produce(prepared))


def main(
    project: str,
    connection_id: int,
    *,
    measurement: bool = False,
    deliver: bool = False,
    decisions: bool = False,
    prepare_result: Callable[[], PreparedResultAttempt] | None = None,
) -> OwnerOutcome | None:
    require(
        prepare_result is None or (measurement and deliver and decisions),
        'Protected prepared attempt requires paired delivery',
    )

    require(
        PROJECT.fullmatch(project) is not None
        and os.environ.get('KAORI_PORTABLE_PROJECT') == project
        and os.geteuid() == 1000
        and not sys.stdin.isatty(),
        'Bound private qualification operator required',
    )
    state = PARENT / project
    for fd, lock in ((8, PARENT / 'lifecycle.lock'), (9, state / 'lifecycle.lock')):
        require(os.readlink(f'/proc/self/fd/{fd}') == str(lock), 'Existing lifecycle locks required')
    require(state.resolve(strict=True) == state, 'Canonical portable state required')
    head = _git('rev-parse', 'HEAD')
    require(not _git('status', '--porcelain', '--untracked-files=all'), 'Clean exact source required')
    installed = _read_private(state / 'installed-source', 128).decode('ascii').strip()
    cluster = _read_private(state / 'cluster-id', 128).decode('ascii').strip()
    require(
        _read_private(state / 'native-local-recovery-verified', 128) == f'{installed} {cluster}\n'.encode('ascii'),
        'Existing native receipt required',
    )
    raw = _read_private(state / RELATIVE / 'intake.json', 16384)
    handoff = _read_private(state / RELATIVE / 'output/public-pins.json', 16384)
    registered = _read_private(state / _REG / 'registration/appointment.json', 4096)
    i, h, p = json.loads(raw), json.loads(handoff), json.loads(registered)
    require(
        i['project'] == h['project'] == p['project'] == project
        and i['cluster'] == h['cluster'] == p['cluster'] == cluster
        and p['connection_id'] == connection_id
        and h['intake_sha256'] == hashlib.sha256(raw).hexdigest(),
        'Exact registered project and connection required',
    )
    image = i['image']
    _binding(project, cluster, head, image)
    for base in (installed, i['source'], p['source_revision']):
        require(re.fullmatch(r'[a-f0-9]{40}', base) is not None, 'Exact source required')
        subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', base, head], check=True, timeout=15)

    def workspace_id():
        return _docker(
            'ps',
            '--no-trunc',
            '-q',
            '--filter',
            'label=com.docker.compose.project=' + project,
            '--filter',
            'label=com.docker.compose.service=workspace',
        )

    workspace = workspace_id()
    require(
        re.fullmatch(r'[a-f0-9]{64}', workspace) is not None
        and _docker('inspect', '--type', 'container', '--format', '{{.Image}}', workspace) == image,
        'Existing exact workspace required',
    )
    name = 'kaori-portable-operator-' + project.rsplit('-', 1)[-1]
    mounts = json.loads(_docker('inspect', '--type', 'container', '--format', '{{json .Mounts}}', name))
    selected = [m for m in mounts if m.get('Destination') == _TOOLS]
    require(
        len(selected) == 1 and selected[0].get('Type') == 'bind' and selected[0].get('RW') is False,
        'Exact public tools mount required',
    )
    tools = selected[0]['Source']
    limit = 2 * _MAX_PUBLIC_INPUT if measurement else _MAX_PUBLIC_INPUT
    public = sys.stdin.buffer.read(limit + 1)
    require(0 < len(public) <= limit, 'Bounded public bundles required')
    release = obs.read_worker_release(ROOT)

    def current():
        require(
            _git('rev-parse', 'HEAD') == head
            and not _git('status', '--porcelain', '--untracked-files=all')
            and workspace_id() == workspace
            and obs.read_worker_release(ROOT) == release
            and _read_private(state / RELATIVE / 'intake.json', 16384) == raw
            and _read_private(state / RELATIVE / 'output/public-pins.json', 16384) == handoff
            and _read_private(state / _REG / 'registration/appointment.json', 4096) == registered,
            'Current exact deployment changed',
        )

    def run(role, nonce, body):
        current()
        args = producer_job(
            project=project,
            cluster=cluster,
            source=head,
            image=image,
            checkout=os.environ['KAORI_PORTABLE_SOURCE'],
            connection_id=connection_id,
            nonce=nonce,
            role=role,
            tools=tools if role.endswith('provenance') else None,
        )
        result = subprocess.run(
            ['docker', *args],
            input=body,
            capture_output=True,
            timeout=240 if role.endswith('provenance') else 25,
            check=False,
        )
        require(
            result.returncode == 0 and 0 < len(result.stdout) <= _MAX, 'Isolated ' + role + ' qualification refused'
        )
        return result.stdout

    if measurement:
        from scripts.devcontainer.worker_authority_ledger_launcher import collect_current_ledger

        # Fail closed before any producer operation, no role or native custody signature.
        sealed = collect_current_ledger(project, connection_id)
        if sealed['state'] != 'current':
            print('CURRENT_MEASUREMENT_INPUTS=NOT_QUALIFIED; current request/ack required', flush=True)
            require(not deliver, 'Live delivery requires a current request and acknowledgement')
            return
        wire = sealed['wire']
        ledger_nonce = sealed['nonce']
        ledger = json.loads(bytes.fromhex(wire))
        ee_release = obs.selected_ee_release()
        require(
            ledger['intent']['ee_digest'] == ee_release.manifest_digest and ee_release != release,
            'Exact accepted selected EE required',
        )
        bundles = json.loads(public)
        worker_nonce, ee_nonce, observer_nonce = (secrets.token_hex(32) for _ in range(3))
        common = {
            'wire': wire,
            'ledger_nonce': ledger_nonce,
            'worker_nonce': worker_nonce,
            'ee_nonce': ee_nonce,
            'observer_nonce': observer_nonce,
        }

        def encoded(value):
            return json.dumps(value, sort_keys=True, separators=(',', ':')).encode('ascii')

        from scripts.devcontainer.worker_registry_epoch import DeferredRegistry

        cold_registry = None
        held: DeferredRegistry | None = None
        if prepare_result is None:
            cold_registry = json.loads(run('measurement-provenance', worker_nonce, encoded({**common, **bundles})))
            current()
        scope = {
            'selected_digest': ledger['intent']['ee_digest'],
            'request_fingerprint': ledger['request']['request_fingerprint'],
            'acknowledgement_fingerprint': ledger['acknowledgement']['acknowledgement_fingerprint'],
            'acknowledged_at': datetime.fromisoformat(ledger['acknowledgement']['acknowledged_at']),
            'expires_at': datetime.fromisoformat(ledger['expires_at']),
        }

        def complete_measurement(result_attempt: PreparedResultAttempt | None = None) -> DecisionProjection | None:
            from contextlib import contextmanager

            from scripts.devcontainer.preflight_refusal_stage import RefusalStage, refusal_stage, timing_stage

            @contextmanager
            def phase(stage: RefusalStage, deadline=None):
                enabled = result_attempt is not None
                with timing_stage(stage, deadline=deadline, enabled=enabled), refusal_stage(stage, enabled=enabled):
                    yield

            result_controller = result_attempt.controller if result_attempt is not None else None
            if result_attempt is not None:
                assert result_controller is not None
                with phase(RefusalStage.PREDECESSOR_BIND):
                    result_attempt.ledger.bind_predecessor(
                        result_controller.appointment, bytes.fromhex(wire), ledger_nonce
                    )
            statement_nonce, delivery_nonce = secrets.token_hex(32), secrets.token_hex(32)
            pool = None
            if result_attempt is not None:
                from scripts.devcontainer.worker_producer_prewarm import FixedProducerPool

                assert result_controller is not None
                with phase(RefusalStage.PRODUCER_POOL_PREPARE):
                    pool = FixedProducerPool(
                        result_controller.transport,
                        result_attempt.launch,
                        observer_nonce,
                        statement_nonce,
                        delivery_nonce,
                        current=result_controller.current,
                    )
                    pool.prepare()
            try:
                with phase(RefusalStage.REGISTRY_PROOF_ISSUE):
                    if result_attempt is not None:
                        require(held is not None, 'Exact verified registry epoch required')
                        assert held is not None
                        current()
                        registry = json.loads(held.issue())
                        current()
                    else:
                        registry = cold_registry
                    require(type(registry) is dict, 'Exact registry evidence required')
                    assert isinstance(registry, dict)
                    remote = json.loads(bytes.fromhex(registry['ee']))['value']
                    ee = obs.VerifiedRegistryWorker(
                        ee_release,
                        remote['evidence_ref'],
                        datetime.fromisoformat(remote['verified_at']),
                        datetime.fromisoformat(remote['expires_at']),
                    )
                    # Scheduling only; isolated roles authenticate both exact proofs.
                    registry_deadline = min(
                        datetime.fromisoformat(
                            json.loads(bytes.fromhex(json.loads(bytes.fromhex(registry[k]))['proof']['statement']))[
                                'expires_at'
                            ]
                        )
                        for k in ('worker', 'ee')
                    )
                with phase(RefusalStage.PAIRED_OBSERVATION):
                    capture = obs.capture_paired_observer(project, release, ee, scope=scope)
                measurement_deadline = min(
                    scope['expires_at'],
                    ee.expires_at,
                    registry_deadline,
                    datetime.fromisoformat(capture['finished']) + timedelta(seconds=60),
                )

                def read_ledger(decision: dict | None = None):
                    if result_attempt is not None:
                        return result_attempt.ledger.collect_predecessor(
                            deadline=measurement_deadline, decision=decision
                        )
                    return collect_current_ledger(project, connection_id, decision=decision)

                def run_measured(role, nonce, body):
                    if pool is not None:
                        return pool.run(role, body, measurement_deadline)
                    return run(role, nonce, body)

                with phase(RefusalStage.OBSERVER_PROOF, measurement_deadline):
                    pair = run_measured(
                        'measurement-observer',
                        observer_nonce,
                        encoded({**common, 'registry': registry, 'capture': capture}),
                    )
                # Fresh independent ledger read must have identical content, ignoring
                # only the prior challenge nonce. Never substitute a newer request.
                with phase(RefusalStage.LEDGER_REFRESH, measurement_deadline):
                    fresh = read_ledger()
                    require(fresh['state'] == 'current', 'Current request/ack no longer qualified')
                    renewed = json.loads(bytes.fromhex(fresh['wire']))
                    require(
                        {k: v for k, v in renewed.items() if k != 'nonce'}
                        == {k: v for k, v in ledger.items() if k != 'nonce'},
                        'Current request/ack changed',
                    )
                source_volume = project + '-remote-review-source'
                require(
                    _docker('volume', 'inspect', '--format', '{{.Name}}', source_volume) == source_volume,
                    'Existing exact remote source volume required',
                )
                evidence = {**common, 'registry': registry, 'observer': pair.hex()}
                if not deliver:
                    result = run('measurement-verify', observer_nonce, encoded(evidence))
                    require(
                        result.strip()
                        == b'CURRENT_MEASUREMENT_INPUTS=PASS; unsigned only; no runtime or execution authority',
                        'Current measurement comparison refused',
                    )
                    current()
                    print(result.decode('ascii').strip(), flush=True)
                    return
                # Exact separate challenges for authorization, native purpose signature,
                # and guarded writer. No role private key is available to this supervisor.
                evidence.update(statement_nonce=statement_nonce, delivery_nonce=delivery_nonce)
                with phase(RefusalStage.MEASUREMENT_REVIEWER, measurement_deadline):
                    approval = json.loads(run_measured('measurement-reviewer', statement_nonce, encoded(evidence)))
                evidence.update(approval)
                current()
                with phase(RefusalStage.MEASUREMENT_CUSTODY, measurement_deadline):
                    signed = json.loads(run_measured('measurement-custody', statement_nonce, encoded(evidence)))
                evidence.update(signed)
                # The original signed expiry may be shorter than observation +60.
                measured = json.loads(bytes.fromhex(evidence['statement']))
                measurement_deadline = min(measurement_deadline, datetime.fromisoformat(measured['expires_at']))
                current()
                args = producer_job(
                    project=project,
                    cluster=cluster,
                    source=head,
                    image=image,
                    checkout=os.environ['KAORI_PORTABLE_SOURCE'],
                    connection_id=connection_id,
                    nonce=delivery_nonce,
                    role='measurement-writer',
                    tools=None,
                )

                def refresh():
                    def checked_ledger():
                        fresh = read_ledger()
                        require(fresh['state'] == 'current', 'Current ledger expired before guarded write')
                        newer = json.loads(bytes.fromhex(fresh['wire']))
                        require(
                            {k: v for k, v in newer.items() if k != 'nonce'}
                            == {k: v for k, v in ledger.items() if k != 'nonce'},
                            'Current ledger changed before guarded write',
                        )
                        return fresh

                    fresh, snapshot = _read_guarded_inputs(
                        current,
                        checked_ledger,
                        lambda: obs.capture_paired_observer(project, release, ee, scope=scope),
                        measurement_deadline,
                    )
                    return {'wire': fresh['wire'], 'ledger_nonce': fresh['nonce'], 'capture': snapshot}

                with phase(RefusalStage.MEASUREMENT_WRITER, measurement_deadline):
                    if pool is not None:
                        pool.writer(
                            'measurement-writer',
                            encoded(evidence),
                            refresh,
                            measurement_deadline,
                            success=b'CURRENT_MEASUREMENT_DELIVERY=PASS; signed evidence only; no runtime or execution authority',
                        )
                    else:
                        guarded_writer(args, encoded(evidence), refresh)
                current()
                print(
                    'CURRENT_MEASUREMENT_DELIVERY=PASS; signed evidence only; no runtime or execution authority',
                    flush=True,
                )
                if decisions:
                    from scripts.devcontainer.runtime_decision_launcher import deliver_runtime_decisions

                    with phase(RefusalStage.RUNTIME_DECISIONS, measurement_deadline):
                        decision_scope = deliver_runtime_decisions(
                            project=project,
                            cluster=cluster,
                            head=head,
                            image=image,
                            connection_id=connection_id,
                            measurement=evidence,
                            current=current,
                            ledger_reader=read_ledger if result_attempt is not None else None,
                            producer_pool=pool,
                            deadline=measurement_deadline,
                        )
                    if result_controller is not None:
                        from scripts.devcontainer.result_controller_attempt import read_current_projection

                        def final_projection():
                            with phase(RefusalStage.PROJECTION_READ, measurement_deadline):
                                return read_current_projection(result_controller, decision_scope, reader=read_ledger)

                        if pool is None:
                            return final_projection()
                        retiring_pool, pool = pool, None

                        def retire():
                            with phase(RefusalStage.PRODUCER_TEARDOWN):
                                return retiring_pool.close()

                        return _final_projection_and_teardown(
                            lambda: current() is not False and result_controller.current(),
                            final_projection,
                            retire,
                            measurement_deadline,
                        )
                return
            finally:
                with phase(RefusalStage.PRODUCER_TEARDOWN):
                    if pool is not None and not pool.close():
                        raise ValueError('Protected producer teardown unverified')

        if prepare_result is not None:
            # Registry verification runs before the admitted closed worker/roles.
            # The same isolated process retains only the verified public result
            # and issues its first 60-second proof after all roles are ready.
            current()
            args = producer_job(
                project=project,
                cluster=cluster,
                source=head,
                image=image,
                checkout=os.environ['KAORI_PORTABLE_SOURCE'],
                connection_id=connection_id,
                nonce=worker_nonce,
                role='measurement-provenance',
                tools=tools,
            )
            with subprocess.Popen(
                ['docker', *args, '--defer-registry-proof'],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            ) as process:
                with DeferredRegistry(process) as held:
                    held.prepare(encoded({**common, **bundles}))
                    current()
                    return execute_prepared_measurement(
                        prepare_result,
                        complete_measurement,
                        project=project,
                        cluster=cluster,
                        source=head,
                        image=image,
                        checkout=os.environ['KAORI_PORTABLE_SOURCE'],
                        connection_id=connection_id,
                    )
        complete_measurement()
        return None

    # Independent remote verification can take time. Capture the live local
    # observation only afterwards so both challenge proofs remain fresh.
    registry_nonce, observer_nonce = secrets.token_hex(32), secrets.token_hex(32)
    registry = run('provenance', registry_nonce, public)
    current()
    capture = obs.capture_observer(project, release)
    observation = run(
        'observer', observer_nonce, json.dumps(capture, separators=(',', ':'), sort_keys=True).encode('ascii')
    )
    body = json.dumps(
        {'provenance': registry.hex(), 'observer': observation.hex(), 'registry_nonce': registry_nonce},
        separators=(',', ':'),
    ).encode('ascii')
    result = run('verify', observer_nonce, body)
    require(
        result.strip() == b'INDEPENDENT_PRODUCER_QUALIFICATION=PASS; no runtime or execution authority',
        'Independent role verification refused',
    )
    current()
    print(result.decode('ascii').strip(), flush=True)


if __name__ == '__main__':
    try:
        if (
            len(sys.argv) not in (3, 4)
            or (len(sys.argv) == 4 and sys.argv[3] not in ('measurement', 'delivery', 'decisions'))
            or re.fullmatch(r'[1-9][0-9]{0,8}', sys.argv[2]) is None
        ):
            raise ValueError()
        main(
            sys.argv[1],
            int(sys.argv[2]),
            measurement=len(sys.argv) == 4,
            deliver=len(sys.argv) == 4 and sys.argv[3] in ('delivery', 'decisions'),
            decisions=len(sys.argv) == 4 and sys.argv[3] == 'decisions',
        )
    except Exception:
        raise SystemExit('Independent producer qualification refused; preserve target.') from None
