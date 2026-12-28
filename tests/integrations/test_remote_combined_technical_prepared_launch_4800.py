"""Exact independent prepared role inspection shape, synthetic Docker capture only."""

from copy import deepcopy
from uuid import uuid4

import pytest

from app.infrastructure_automation.remote_combined_technical_lifecycle import CombinedLaunchReservation
from scripts.devcontainer import worker_combined_technical_prepared_launch as service
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_result_launch import WorkerMount


@pytest.fixture
def expected():
    scope = {
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
    }
    bound = BoundLedger(
        'kaori-dev-fresh-vscode-' + 'a' * 16,
        str(uuid4()),
        'a' * 40,
        'a' * 40,
        'sha256:' + 'b' * 64,
        '/workspace/kaori',
        2,
        1,
        scope,
        b'',
        b'',
        b'',
        lambda: None,
    )
    return bound, CombinedLaunchReservation(str(uuid4()), '7' * 64), '8' * 64


def inspection(bound, reservation, request_fp, role, phase):
    args = service.prepared_role_args(bound, reservation, request_fp, role)
    mounts = []
    env = {'PATH': '/usr/bin', 'TZ': 'UTC'}
    labels = {}
    for i, arg in enumerate(args):
        if arg == '--mount':
            fields = dict(x.split('=', 1) for x in args[i + 1].split(',') if '=' in x)
            mounts.append(WorkerMount(fields['type'], fields['source'], fields['target'], fields.get('volume-subpath')))
        elif arg == '-e':
            k, v = args[i + 1].split('=', 1)
            env[k] = v
        elif arg == '--label':
            k, v = args[i + 1].split('=', 1)
            labels[k] = v
    network = args[args.index('--network') + 1]
    live = phase == 'running'
    row = {
        'Id': 'd' * 64,
        'Image': bound.image,
        'State': {'Status': phase, 'Running': live, 'Pid': 10 if live else 0},
        'Config': {
            'Image': bound.image,
            'User': '1000:1000',
            'Entrypoint': ['python'],
            'WorkingDir': '/workspace/kaori',
            'Cmd': args[args.index(bound.image) + 1 :],
            'Labels': labels,
            'Env': [f'{k}={v}' for k, v in env.items()],
            'OpenStdin': True,
            'Tty': False,
            'Healthcheck': {'Test': ['NONE']},
        },
        'HostConfig': {
            'Mounts': [m.host_config() for m in mounts],
            'Tmpfs': {'/tmp': 'rw,nosuid,nodev,size=64m'},
            'NetworkMode': network,
            'PidMode': '',
            'IpcMode': 'none',
            'Privileged': False,
            'ReadonlyRootfs': True,
            'CapDrop': ['ALL'],
            'CapAdd': None,
            'SecurityOpt': ['no-new-privileges:true'],
            'RestartPolicy': {'Name': 'no', 'MaximumRetryCount': 0},
            'AutoRemove': False,
            'PidsLimit': 64,
            'LogConfig': {'Type': 'none', 'Config': {}},
        },
        'Mounts': [
            {
                'Type': m.kind,
                'Name': m.source if m.kind == 'volume' else '',
                'Source': m.source,
                'Destination': m.target,
                'RW': False,
            }
            for m in mounts
        ],
        'NetworkSettings': {'Networks': {network: {}} if live else {}},
    }
    return row, ('PATH=/usr/bin', 'TZ=UTC')


@pytest.mark.parametrize('role', sorted(service.ROLES))
@pytest.mark.parametrize('phase', ['created', 'running', 'exited'])
def test_prepared_exact_role_capture_passes_and_every_drift_denies(expected, role, phase):
    bound, reservation, fp = expected
    row, env = inspection(bound, reservation, fp, role, phase)

    def qualify(value):
        return service.qualify_prepared_role(bound, reservation, fp, role, 'd' * 64, env, value, phase=phase)

    assert qualify(row)
    for key, mutate in (
        ('extra-mount', lambda r: r['Mounts'].append({'Destination': '/unexpected'})),
        ('rw', lambda r: r['Mounts'][0].update(RW=True)),
        ('wrong-source', lambda r: r['Mounts'][0].update(Source='/wrong', Name='wrong')),
        ('wrong-cmd', lambda r: r['Config']['Cmd'].append('extra')),
        ('extra-env', lambda r: r['Config']['Env'].append('DATABASE_URL=bad')),
        ('network', lambda r: r['HostConfig'].update(NetworkMode='host')),
        ('privilege', lambda r: r['HostConfig'].update(Privileged=True)),
        ('capacity', lambda r: r['HostConfig'].update(CapAdd=['SYS_ADMIN'])),
        ('role', lambda r: r['Config']['Labels'].update({'kaori.combined.launch-nonce': '0' * 64})),
        ('other-network', lambda r: r['NetworkSettings']['Networks'].update({'foreign': {}})),
        ('phase', lambda r: r['State'].update(Status='dead', Running=False, Pid=0)),
        ('pid', lambda r: r['HostConfig'].update(PidMode='host')),
        ('ipc', lambda r: r['HostConfig'].update(IpcMode='host')),
        ('image', lambda r: r.update(Image='sha256:' + 'f' * 64)),
    ):
        drift = deepcopy(row)
        mutate(drift)
        assert not qualify(drift), key
