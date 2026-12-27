"""Protected paired runtime decision receipt supervisor, not an execution entrypoint."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
from concurrent.futures import ThreadPoolExecutor

from scripts.devcontainer.portable_docker import ROOT
from scripts.devcontainer.portable_worker_custody_setup import (
    RELATIVE,
    RUNTIME_RELATIVE,
    _binding,
    _job,
    _mount,
    require,
)
from scripts.devcontainer.preflight_refusal_stage import RefusalStage, refusal_stage, timing_stage

_MAX = 262144


def decision_job(
    *, project: str, cluster: str, source: str, image: str, checkout: str, connection_id: int, role: str
) -> list[str]:
    _binding(project, cluster, source, image)
    require(
        role in ('reviewer', 'admission', 'transition', 'writer') and type(connection_id) is int and connection_id > 0,
        'Exact decision job role/scope required',
    )
    args = _job(project, checkout, network=project + '_default' if role in ('admission', 'transition') else 'none')
    args += ['--interactive', '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m']
    for relative, dest in ((RELATIVE, 'worker-attachment-input'), (RUNTIME_RELATIVE, 'runtime-authority-input')):
        for name in ('intake.json', 'output/public-pins.json'):
            args += [
                '--mount',
                _mount(project, relative + '/' + name, '/run/kaori/' + dest + '/' + name.rsplit('/', 1)[-1]),
            ]
    args += [
        '--mount',
        _mount(project, 'worker-deployment-principals/registration', '/run/kaori/worker-deployment-principals'),
        '--mount',
        f'type=volume,source={project}-remote-review-source,target=/run/kaori/remote-preflight-source,volume-nocopy,readonly',
        '--mount',
        f'type=volume,source={project}-automation-worker-authority,target=/run/kaori/automation-worker-authority,volume-nocopy'
        + ('' if role == 'writer' else ',readonly'),
    ]
    if role == 'reviewer':
        args += [
            '--mount',
            _mount(
                project, 'worker-deployment-principals/reviewer/identity.pem', '/run/kaori/principal-role/identity.pem'
            ),
        ]
    elif role in ('admission', 'transition'):
        args += [
            '--mount',
            _mount(project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
            '--mount',
            _mount(
                project,
                RUNTIME_RELATIVE + '/identities/' + role + '.pem',
                '/run/kaori/worker-authority-custody/' + role + '.pem',
            ),
            '-e',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
            '-e',
            'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
        ]
    else:
        args[args.index('--user') + 1] = '0:0'
        args += [
            '--cap-add',
            'DAC_OVERRIDE',
            '-e',
            'GIT_CONFIG_COUNT=1',
            '-e',
            'GIT_CONFIG_KEY_0=safe.directory',
            '-e',
            'GIT_CONFIG_VALUE_0=/run/kaori/remote-preflight-source',
        ]
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.devcontainer.runtime_decision_delivery',
        role,
        project,
        str(connection_id),
    ]


def deliver_runtime_decisions(
    *,
    project,
    cluster,
    head,
    image,
    connection_id,
    measurement,
    current,
    ledger_reader=None,
    producer_pool=None,
    deadline=None,
):
    from scripts.devcontainer.worker_authority_ledger_launcher import collect_current_ledger
    from scripts.devcontainer.worker_evidence_launcher import _read_guarded_inputs, guarded_writer

    def encode(value):
        return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')

    payload = json.loads(bytes.fromhex(measurement['statement']))
    selector = payload['selector']
    # Derive only from the exact independently authorized signed measurement,
    # never from a user-supplied identity. The reader resolves current actors.
    scope = {k: selector[k] for k in ('worker_identity', 'runtime_identity', 'request_fingerprint')}
    scope['measurement_fingerprint'] = hashlib.sha256(
        encode({'payload': payload, 'signature': measurement['signature']})
    ).hexdigest()

    from scripts.devcontainer import worker_authority_observation as obs

    release = obs.read_worker_release(ROOT)
    selected = obs.selected_ee_release()
    require(
        selector['execution_environment_digest'] == selected.manifest_digest,
        'Exact selected execution environment required',
    )

    def fresh():
        def observe():
            observed = obs.observe_local_worker(project, release)
            require(
                observed is not None
                and observed.worker_identity == scope['worker_identity']
                and observed.runtime_id == scope['runtime_identity'],
                'Actual measured worker identity changed',
            )
            # Cache metadata only: no EE execution or image pull.
            obs._inspect_selected_ee(selected)

        def read():
            result = (
                ledger_reader(scope)
                if ledger_reader is not None
                else collect_current_ledger(project, connection_id, decision=scope)
            )
            require(result['state'] == 'current', 'Current measured predecessor not qualified')
            return result

        if deadline is not None:
            result, _ = _read_guarded_inputs(current, read, observe, deadline)
        else:
            current()
            observe()
            result = read()
        return {'wire': result['wire'], 'nonce': result['nonce']}

    with (
        timing_stage(RefusalStage.RUNTIME_DECISION_PROJECTION, deadline=deadline, enabled=producer_pool is not None),
        refusal_stage(RefusalStage.RUNTIME_DECISION_PROJECTION, enabled=producer_pool is not None),
    ):
        first = fresh()
    from scripts.devcontainer.portable_docker import PARENT
    from scripts.devcontainer.portable_worker_custody_setup import _read_private

    state = PARENT / project
    data = _read_private(state / RUNTIME_RELATIVE / 'intake.json', 16384)
    pins = _read_private(state / RUNTIME_RELATIVE / 'output/public-pins.json', 16384)
    native = json.loads(data)
    handoff = json.loads(pins)
    require(
        native['project'] == project
        and native['cluster'] == cluster
        and native['image'] == image
        and handoff['intake_sha256'] == hashlib.sha256(data).hexdigest(),
        'Exact runtime authority custody handoff required',
    )
    subprocess.run(
        ['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', native['source'], head], check=True, timeout=15
    )

    def context():
        current()
        require(
            _read_private(state / RUNTIME_RELATIVE / 'intake.json', 16384) == data
            and _read_private(state / RUNTIME_RELATIVE / 'output/public-pins.json', 16384) == pins,
            'Runtime authority custody changed',
        )

    def args(role):
        return decision_job(
            project=project,
            cluster=cluster,
            source=head,
            image=image,
            checkout=os.environ['KAORI_PORTABLE_SOURCE'],
            connection_id=connection_id,
            role=role,
        )

    def run(role, body):
        context()
        if producer_pool is not None:
            require(deadline is not None, 'Exact prepared decision deadline required')
            return json.loads(producer_pool.run('decision-' + role, encode(body), deadline))
        result = subprocess.run(
            ['docker', *args(role)], input=encode(body), capture_output=True, timeout=30, check=False
        )
        require(result.returncode == 0 and 0 < len(result.stdout) <= _MAX, 'Isolated runtime ' + role + ' refused')
        return json.loads(result.stdout)

    nonces = {
        purpose: {'statement_nonce': secrets.token_hex(32), 'delivery_nonce': secrets.token_hex(32)}
        for purpose in ('admission', 'transition')
    }
    body = {**first, 'scope': scope, 'measurement_selector': selector, 'authorization_nonces': nonces}
    with (
        timing_stage(RefusalStage.RUNTIME_DECISION_REVIEWER, deadline=deadline, enabled=producer_pool is not None),
        refusal_stage(RefusalStage.RUNTIME_DECISION_REVIEWER, enabled=producer_pool is not None),
    ):
        body.update(run('reviewer', body))
    # Distinct native provider roles can run concurrently; no shared key,
    # transaction or writer access. Preserve the original bounded deadline.
    with (
        timing_stage(RefusalStage.RUNTIME_DECISION_SIGNERS, deadline=deadline, enabled=producer_pool is not None),
        refusal_stage(RefusalStage.RUNTIME_DECISION_SIGNERS, enabled=producer_pool is not None),
    ):
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(run, 'admission', body)
            t = pool.submit(run, 'transition', body)
            signed = (a.result(), t.result())
        require(
            [s['purpose'] for s in signed] == ['admission', 'transition'],
            'Exact signed runtime decision purposes required',
        )
    body['signatures'] = {s['purpose']: s['signature'] for s in signed}
    context()

    def refresh():
        context()
        result = fresh()
        context()
        return result

    success = b'CURRENT_RUNTIME_DECISION_DELIVERY=PASS; signed evidence only; no runtime or execution authority'
    with (
        timing_stage(RefusalStage.RUNTIME_DECISION_WRITER, deadline=deadline, enabled=producer_pool is not None),
        refusal_stage(RefusalStage.RUNTIME_DECISION_WRITER, enabled=producer_pool is not None),
    ):
        if producer_pool is not None:
            require(deadline is not None, 'Exact prepared decision deadline required')
            producer_pool.writer('decision-writer', encode(body), refresh, deadline, success=success)
        else:
            guarded_writer(args('writer'), encode(body), refresh, success=success)
    context()
    print('CURRENT_RUNTIME_DECISION_DELIVERY=PASS; signed evidence only; no runtime or execution authority', flush=True)
    return scope  # derived exclusively from the exact signed measurement, not a new selector
