"""Fixed result worker launch identity and native container contract regressions."""

from uuid import uuid4

import pytest

from tests.integrations.test_result_worker_delivery_5557 import context  # noqa: F401
from tests.integrations.test_runtime_decision_delivery_5562 import current  # noqa: F401


@pytest.fixture
def spec():
    from scripts.devcontainer.worker_authority_observation import selected_ee_release
    from scripts.devcontainer.worker_result_launch import launch_contract

    return launch_contract(
        project='kaori-dev-fresh-vscode-' + 'a' * 16,
        connection_id=2,
        checkout='/workspace/kaori',
        task_id=str(uuid4()),
        launch_nonce='a' * 64,
        broker_pin='b' * 64,
        namespace='container:' + 'c' * 64,
        image_id=selected_ee_release().manifest_digest,
        image_env=('PATH=/usr/local/bin:/usr/bin:/bin',),
    )


def test_fixed_worker_command_has_only_exact_read_only_mounts(spec):
    from scripts.devcontainer.worker_result_launch import create_args

    args = create_args(spec)
    assert args[0] == 'create' and args[args.index('--network') + 1] == spec.namespace
    assert args[args.index('--user') + 1] == '1000:1000'
    assert args[args.index('--cap-drop') + 1] == 'ALL'
    assert '--cap-add' not in args and '--privileged' not in args
    assert '--read-only' in args and '--interactive' in args
    assert args[args.index('--ipc') + 1] == 'private'
    assert args[args.index('--shm-size') + 1] == '64m'
    assert all(
        m.target.startswith(('/workspace/kaori/', '/run/kaori/')) or m.target in ('/etc/passwd', '/etc/group')
        for m in spec.mounts
    )
    assert {m.target for m in spec.mounts if m.target.startswith('/etc/')} == {'/etc/passwd', '/etc/group'}
    from scripts.devcontainer.worker_result_identity import identity_volume_name

    assert all(
        m.kind == 'volume'
        and m.source == identity_volume_name(spec.project, spec.launch_nonce)
        and m.subpath == m.target.split('/')[-1]
        for m in spec.mounts
        if m.target.startswith('/etc/')
    )
    assert all('readonly' in m.cli() for m in spec.mounts)
    assert len([m for m in spec.mounts if m.target.endswith('identity.pem')]) == 1
    assert not any(
        x in ' '.join(args)
        for x in (
            'postgresql-runtime',
            'docker.sock',
            '/reviewer/identity.pem',
            '/observer/identity.pem',
            'measurement.pem',
        )
    )
    assert args[-9:] == [
        spec.image_ref,
        '-B',
        '-m',
        'scripts.devcontainer.worker_result_runtime',
        spec.project,
        '2',
        spec.task_id,
        spec.launch_nonce,
        spec.broker_pin,
    ]


def inspection(spec):
    return {
        'Id': 'd' * 64,
        'Image': spec.image_id,
        'State': {
            'Status': 'created',
            'Running': False,
            'Pid': 0,
            'ExitCode': 0,
            'Paused': False,
            'Restarting': False,
            'Dead': False,
            'OOMKilled': False,
        },
        'Config': {
            'Image': spec.image_ref,
            'User': '1000:1000',
            'WorkingDir': '/workspace/kaori',
            'Entrypoint': ['python'],
            'Cmd': list(spec.command),
            'Labels': spec.labels,
            'Env': list(spec.env),
            'AttachStdin': True,
            'AttachStdout': True,
            'AttachStderr': True,
            'OpenStdin': True,
            'StdinOnce': True,
            'Tty': False,
            'Healthcheck': {'Test': ['NONE']},
        },
        'HostConfig': {
            'Mounts': [m.host_config() for m in spec.mounts],
            'Binds': None,
            'Tmpfs': {'/tmp': 'rw,nosuid,nodev,size=64m,mode=1777'},
            'NetworkMode': spec.namespace,
            'PidMode': '',
            'IpcMode': 'private',
            'ShmSize': 64 * 1024 * 1024,
            'CapDrop': ['ALL'],
            'CapAdd': None,
            'SecurityOpt': ['no-new-privileges:true'],
            'PidsLimit': 64,
            'Privileged': False,
            'ReadonlyRootfs': True,
            'RestartPolicy': {'Name': 'no', 'MaximumRetryCount': 0},
            'AutoRemove': False,
            'LogConfig': {'Type': 'none', 'Config': {}},
            'Devices': [],
            'DeviceRequests': None,
            'Init': None,
            'Sysctls': None,
            'PortBindings': {},
            'VolumesFrom': None,
            'ExtraHosts': None,
            'Links': None,
        },
        'Mounts': [
            {
                'Type': m.kind,
                'Name': m.source if m.kind == 'volume' else '',
                'Source': m.source,
                'Destination': m.target,
                'RW': False,
            }
            for m in spec.mounts
        ],
    }


@pytest.mark.parametrize(
    'drift',
    [
        'none',
        'image',
        'started',
        'privileged',
        'caps',
        'network',
        'pid',
        'ipc_shared',
        'ipc_disabled',
        'shm_size',
        'extra_mount',
        'rw',
        'subpath',
        'cmd',
        'env',
        'label',
        'pids',
        'restart',
        'tty',
    ],
)
def test_closed_launch_contract_refuses_drift(spec, drift):
    from scripts.devcontainer.worker_result_launch import qualify_container

    row = inspection(spec)
    h, c, s = row['HostConfig'], row['Config'], row['State']
    if drift == 'image':
        row['Image'] = 'sha256:' + '0' * 64
    elif drift == 'started':
        s.update(Status='running', Running=True, Pid=101)
    elif drift == 'privileged':
        h['Privileged'] = True
    elif drift == 'caps':
        h['CapAdd'] = ['CAP_NET_ADMIN']
    elif drift == 'network':
        h['NetworkMode'] = 'host'
    elif drift == 'pid':
        h['PidMode'] = 'host'
    elif drift == 'ipc_shared':
        h['IpcMode'] = 'host'
    elif drift == 'ipc_disabled':
        h['IpcMode'] = 'none'
    elif drift == 'shm_size':
        h['ShmSize'] = 0
    elif drift == 'extra_mount':
        row['Mounts'].append({'Destination': '/var/run/docker.sock', 'RW': True})
    elif drift == 'rw':
        row['Mounts'][0]['RW'] = True
    elif drift == 'subpath':
        next(x for x in h['Mounts'] if x.get('VolumeOptions', {}).get('Subpath'))['VolumeOptions']['Subpath'] = (
            'other-project/identity.pem'
        )
    elif drift == 'cmd':
        c['Cmd'] = ['-c', 'arbitrary']
    elif drift == 'env':
        c['Env'] = [*c['Env'], 'DATABASE_URL=unexpected']
    elif drift == 'label':
        c['Labels'] = {**c['Labels'], 'kaori.result.launch-nonce': 'f' * 64}
    elif drift == 'pids':
        h['PidsLimit'] = 0
    elif drift == 'restart':
        h['RestartPolicy']['Name'] = 'always'
    elif drift == 'tty':
        c['Tty'] = True
    assert qualify_container(spec, row, 'd' * 64, phase='created') == (drift == 'none')


@pytest.mark.parametrize(
    'kwargs',
    [
        {'namespace': 'host'},
        {'broker_pin': 'no'},
        {'checkout': '/workspace/../unsafe'},
        {'project': 'other'},
        {'task_id': 'bad'},
        {'image_id': 'sha256:' + '0' * 64},
    ],
)
def test_launch_binding_refuses_unqualified_target(spec, kwargs):
    from scripts.devcontainer.worker_result_launch import launch_contract

    values = {
        k: getattr(spec, k)
        for k in (
            'project',
            'connection_id',
            'checkout',
            'task_id',
            'launch_nonce',
            'broker_pin',
            'namespace',
            'image_id',
            'image_env',
        )
    }
    with pytest.raises(ValueError):
        launch_contract(**(values | kwargs))


@pytest.mark.parametrize('fault', ['none', 'wrong_task', 'wrong_nonce', 'expired', 'extra', 'trailing', 'started'])
def test_fixed_worker_entry_context_refuses_unbound_intake(context, fault):  # noqa: F811
    from dataclasses import replace
    from io import BytesIO

    from app.bootstrap.result_key_operator import context_wire
    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer.worker_result_runtime import read_queued_context

    p, _, value, now = context
    task, nonce = value.scope['task_id'], value.scope['launch_nonce']
    if fault == 'wrong_task':
        task = str(uuid4())
    elif fault == 'wrong_nonce':
        nonce = '0' * 64
    elif fault == 'expired':
        now = value.expires_at
    elif fault == 'started':
        value = replace(value, started_at=now, start_fingerprint='1' * 64)
    packet = {'kind': 'queued-context', 'scope': value.scope, 'context': context_wire(value).hex()}
    if fault == 'extra':
        packet['arbitrary_command'] = 'not permitted'
    raw = canonical_statement(packet) + (b' ' if fault == 'trailing' else b'') + b'\n'
    if fault == 'none':
        assert read_queued_context(p, BytesIO(raw), task_id=task, launch_nonce=nonce, now=now) == value
    else:
        with pytest.raises(ValueError):
            read_queued_context(p, BytesIO(raw), task_id=task, launch_nonce=nonce, now=now)


@pytest.mark.parametrize(
    'fault',
    ['none', 'worker_drift', 'gate_open', 'gate_drift', 'old_capture', 'wrong_broker', 'wrong_role', 'wrong_launch'],
)
def test_independent_observer_only_signs_exact_closed_launch(current, fault):  # noqa: F811
    from dataclasses import asdict, replace
    from datetime import timedelta

    from app.bootstrap.result_transaction_operator import LaunchIdentity, OwnerRequest, request_ref, request_wire
    from app.bootstrap.runtime_decision_operator import encode_projection, project_current_decisions
    from scripts.devcontainer.worker_authority_observation import selected_ee_release
    from scripts.devcontainer.worker_authority_principals import verify_role_proof
    from scripts.devcontainer.worker_result_launch import launch_contract
    from scripts.devcontainer.worker_result_network import GateBinding, expected_readback
    from scripts.devcontainer.worker_result_observer import sign_launch_observation

    p, keys, ledger, prep, review, scope, now, _ = current
    projection = project_current_decisions(p, ledger, prep, review, scope, nonce='1' * 64, now=now)
    assert projection is not None
    spec = launch_contract(
        project=p.project,
        connection_id=p.connection_id,
        checkout='/workspace/kaori',
        task_id=str(uuid4()),
        launch_nonce='a' * 64,
        broker_pin='b' * 64,
        namespace='container:' + 'c' * 64,
        image_id=selected_ee_release().manifest_digest,
        image_env=('PATH=/usr/bin',),
    )
    launch = LaunchIdentity(spec.task_id, spec.launch_nonce, 'd' * 64)
    gate = GateBinding(p.project, 'e' * 64, 'f' * 64, '172.30.0.2', 'sha256:' + '1' * 64, spec.launch_nonce)
    worker = inspection(spec)
    gate_row = {
        'Id': 'c' * 64,
        'Image': gate.image,
        'State': {'Running': True},
        'Config': {
            'Labels': {'kaori.result.egress-nonce': spec.launch_nonce},
            'User': '0:0',
            'Entrypoint': ['/bin/sh'],
            'Cmd': ['-c', 'exec sleep 210'],
            'Env': ['TZ=UTC'],
        },
        'HostConfig': {
            'Privileged': False,
            'ReadonlyRootfs': True,
            'CapDrop': ['ALL'],
            'CapAdd': ['CAP_NET_ADMIN'],
            'SecurityOpt': ['no-new-privileges:true'],
            'PidMode': '',
            'NetworkMode': gate.network_id,
        },
        'NetworkSettings': {'Networks': {p.project + '_default': {'NetworkID': gate.network_id}}},
        'Mounts': [],
    }
    packed = {
        'schema': 'kaori.automation.result_closed_launch_capture.v1',
        'observed_at': now.isoformat(),
        'binding': {
            k: getattr(spec, k)
            for k in (
                'project',
                'connection_id',
                'checkout',
                'task_id',
                'launch_nonce',
                'broker_pin',
                'namespace',
                'image_id',
                'image_env',
            )
        },
        'gate': asdict(gate),
        'worker_row': worker,
        'gate_row': gate_row,
        'rules': expected_readback(()),
    }
    if fault == 'worker_drift':
        worker['HostConfig']['ReadonlyRootfs'] = False
    elif fault == 'gate_open':
        packed['rules'] = expected_readback(
            (('172.30.0.2', 8200), ('192.168.1.2', 22), ('192.168.1.3', 22), ('192.168.1.4', 22)),
            cutoff=(now + timedelta(seconds=30)).replace(microsecond=0),
            timeout_seconds=29,
        )
    elif fault == 'gate_drift':
        gate_row['HostConfig']['CapAdd'] = ['CAP_SYS_ADMIN']
    elif fault == 'old_capture':
        packed['observed_at'] = (now - timedelta(seconds=31)).isoformat()
    elif fault == 'wrong_launch':
        launch = replace(launch, container_id='0' * 64)
    request = OwnerRequest('activate', launch, scope, encode_projection(projection))
    proof = sign_launch_observation(
        p,
        keys['reviewer' if fault == 'wrong_role' else 'observer'],
        request_wire(request),
        packed,
        checkout=spec.checkout,
        broker_pin='0' * 64 if fault == 'wrong_broker' else spec.broker_pin,
        gate_image=gate.image,
        nonce='2' * 64,
        now=now,
    )
    assert (proof is not None) == (fault == 'none')
    if proof:
        assert verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='observer',
            operation='observe-result-launch',
            content_ref=request_ref(p, request),
            nonce=proof.nonce,
            now=now,
        )


@pytest.mark.parametrize(
    'fault', ['none', 'wrong_container', 'gate_present', 'remote_claim', 'stale_observation', 'wrong_role']
)
def test_observer_failure_only_after_exact_fresh_local_absence(context, fault):  # noqa: F811
    from dataclasses import asdict
    from datetime import timedelta

    from app.bootstrap.result_failure_operator import ResultClosure, closure_ref
    from app.bootstrap.result_transaction_operator import LaunchIdentity, failure_wire
    from scripts.devcontainer.worker_authority_observation import selected_ee_release
    from scripts.devcontainer.worker_authority_principals import verify_role_proof
    from scripts.devcontainer.worker_result_launch import launch_contract
    from scripts.devcontainer.worker_result_network import GateBinding, expected_readback
    from scripts.devcontainer.worker_result_observer import sign_removal_observation

    p, keys, value, now = context
    spec = launch_contract(
        project=p.project,
        connection_id=p.connection_id,
        checkout='/workspace/kaori',
        task_id=value.scope['task_id'],
        launch_nonce=value.scope['launch_nonce'],
        broker_pin='b' * 64,
        namespace='container:' + 'c' * 64,
        image_id=selected_ee_release().manifest_digest,
        image_env=('PATH=/usr/bin',),
    )
    launch = LaunchIdentity(spec.task_id, spec.launch_nonce, 'd' * 64)
    gate = GateBinding(p.project, 'e' * 64, 'f' * 64, '172.30.0.2', 'sha256:' + '1' * 64, spec.launch_nonce)
    gate_row = {
        'Id': 'c' * 64,
        'Image': gate.image,
        'State': {'Running': True},
        'Config': {
            'Labels': {'kaori.result.egress-nonce': spec.launch_nonce},
            'User': '0:0',
            'Entrypoint': ['/bin/sh'],
            'Cmd': ['-c', 'exec sleep 210'],
            'Env': ['TZ=UTC'],
        },
        'HostConfig': {
            'Privileged': False,
            'ReadonlyRootfs': True,
            'CapDrop': ['ALL'],
            'CapAdd': ['CAP_NET_ADMIN'],
            'SecurityOpt': ['no-new-privileges:true'],
            'PidMode': '',
            'NetworkMode': gate.network_id,
        },
        'NetworkSettings': {'Networks': {p.project + '_default': {'NetworkID': gate.network_id}}},
        'Mounts': [],
    }
    capture = {
        'schema': 'kaori.automation.result_closed_launch_capture.v1',
        'observed_at': now.isoformat(),
        'binding': {
            k: getattr(spec, k)
            for k in (
                'project',
                'connection_id',
                'checkout',
                'task_id',
                'launch_nonce',
                'broker_pin',
                'namespace',
                'image_id',
                'image_env',
            )
        },
        'gate': asdict(gate),
        'worker_row': inspection(spec),
        'gate_row': gate_row,
        'rules': expected_readback(()),
    }
    closed = value.expires_at + timedelta(seconds=1)
    closure = ResultClosure(launch.container_id, launch.launch_nonce, 'timeout', closed, True, False)
    observed = closed + timedelta(seconds=1)
    removal = {
        'schema': 'kaori.automation.result_removed_capture.v1',
        'observed_at': observed.isoformat(),
        'worker_id': launch.container_id,
        'gate_id': 'c' * 64,
        'worker_rows': [],
        'gate_rows': [],
        'remote_cessation_verified': False,
    }
    if fault == 'wrong_container':
        removal['worker_id'] = '0' * 64
    elif fault == 'gate_present':
        removal['gate_rows'] = ['c' * 64]
    elif fault == 'remote_claim':
        removal['remote_cessation_verified'] = True
    elif fault == 'stale_observation':
        observed += timedelta(seconds=31)
    proof = sign_removal_observation(
        p,
        keys['reviewer' if fault == 'wrong_role' else 'observer'],
        failure_wire(value, launch, closure),
        capture,
        removal,
        checkout=spec.checkout,
        broker_pin=spec.broker_pin,
        gate_image=gate.image,
        nonce='e' * 64,
        now=observed,
    )
    assert (proof is not None) == (fault == 'none')
    if proof:
        assert verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='observer',
            operation='observe-result-cessation',
            content_ref=closure_ref(value, closure),
            nonce=proof.nonce,
            now=observed,
        )


def test_observer_job_never_mounts_docker_database_or_private_custody(context):  # noqa: F811
    from scripts.devcontainer.worker_result_observer import observer_job

    p, *_ = context
    argv = observer_job(
        project=p.project,
        cluster=p.cluster,
        source=p.source_revision,
        image='sha256:' + 'c' * 64,
        checkout='/workspace/kaori',
        connection_id=p.connection_id,
        broker_pin='b' * 64,
        gate_image='sha256:' + 'a' * 64,
        nonce='d' * 64,
    )
    assert argv[argv.index('--network') + 1] == 'none'
    assert any('/observer/identity.pem' in v for v in argv)
    assert not any(
        v in ' '.join(argv)
        for v in (
            'docker.sock',
            'postgresql-runtime',
            'reviewer/identity.pem',
            'ssh-material-broker/identity.pem',
            'measurement.pem',
        )
    )
