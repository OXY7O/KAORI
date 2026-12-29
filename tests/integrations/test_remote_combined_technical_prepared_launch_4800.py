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


def inspection(bound, reservation, request_fp, role, phase, args_fn=service.prepared_role_args):
    args = args_fn(bound, reservation, request_fp, role)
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


@pytest.mark.parametrize('role', ['measurement', 'reviewer', 'admission', 'transition'])
@pytest.mark.parametrize('phase', ['created', 'running', 'exited'])
def test_independent_native_decision_role_mounts_and_drift(expected, role, phase):
    from scripts.devcontainer.worker_combined_technical_decision_role import decision_role_args, qualify_decision_role

    bound, reservation, fp = expected
    from scripts.devcontainer.worker_combined_technical_public_release import release_volume_name

    pins = 'e' * 64 if role == 'measurement' else None
    args = decision_role_args(bound, reservation, fp, role, release_digest=pins)
    row, env = inspection(
        bound,
        reservation,
        fp,
        role,
        phase,
        args_fn=lambda b, r, f, k: decision_role_args(b, r, f, k, release_digest=pins),
    )
    assert qualify_decision_role(bound, reservation, fp, role, 'd' * 64, env, row, phase=phase, release_digest=pins)
    assert not any('setup-db' in arg or 'remote-combined-technical-source' in arg for arg in args)
    assert not any('type=bind,' in arg and '/.devcontainer' in arg for arg in args)
    for name in ('automation-worker-image', 'automation-worker-release.json'):
        mount = (
            f'type=volume,source={release_volume_name(bound.project, reservation.nonce)},'
            f'target=/workspace/kaori/.devcontainer/{name},volume-subpath={name},volume-nocopy,readonly'
        )
        assert (mount in args) == (role == 'measurement')
    if role == 'measurement':
        assert args[-1] == pins
        drift = deepcopy(row)
        next(m for m in drift['HostConfig']['Mounts'] if m['Target'].endswith('automation-worker-image'))[
            'VolumeOptions'
        ]['Subpath'] = 'automation-worker-release.json'
        assert not qualify_decision_role(
            bound, reservation, fp, role, 'd' * 64, env, drift, phase=phase, release_digest=pins
        )

    if role in ('measurement', 'reviewer'):
        assert args[args.index('--network') + 1] == 'none'
        assert not any('/worker-authority-custody/' in arg for arg in args)
        identity = 'observer' if role == 'measurement' else 'reviewer'
        assert any('/' + identity + '/identity.pem' in arg for arg in args)
    else:
        assert args[args.index('--network') + 1] == bound.project + '_default'
        assert not any('/principal-role/identity.pem' in arg for arg in args)
        assert sum('/worker-authority-custody/' in arg for arg in args) == 1
        assert any('/worker-authority-custody/' + role + '.pem' in arg for arg in args)
    for mutate in (
        lambda r: r['Config']['Labels'].update({'kaori.combined.owner-role': 'reviewer'}),
        lambda r: r['HostConfig'].update(Privileged=True),
        lambda r: r['Mounts'][0].update(RW=True),
        lambda r: r['Config']['Cmd'].append('extra'),
    ):
        drift = deepcopy(row)
        mutate(drift)
        assert not qualify_decision_role(
            bound, reservation, fp, role, 'd' * 64, env, drift, phase=phase, release_digest=pins
        )


@pytest.mark.parametrize('role', ['writer', 'readback'])
@pytest.mark.parametrize('phase', ['created', 'running', 'exited'])
def test_publication_role_root_writer_only_exact_single_rw_mount(expected, role, phase):
    from scripts.devcontainer.worker_combined_technical_publication_role import (
        publication_role_args,
        qualify_publication_role,
    )

    bound, reservation, fp = expected
    args = publication_role_args(bound, reservation, role)
    row, env = inspection(
        bound, reservation, fp, role, phase, args_fn=lambda b, r, f, k: publication_role_args(b, r, k)
    )
    if role == 'writer':
        row['Config']['User'] = '0:0'
        row['HostConfig']['CapAdd'] = ['DAC_OVERRIDE']
        for mount in row['HostConfig']['Mounts']:
            if mount['Target'] == '/run/kaori/combined-authority-writer':
                mount['ReadOnly'] = False
        for mount in row['Mounts']:
            if mount['Destination'] == '/run/kaori/combined-authority-writer':
                mount['RW'] = True
        assert sum(arg.startswith('type=') and 'readonly' not in arg for arg in args) == 1
    else:
        assert all('readonly' in arg for arg in args if arg.startswith('type='))
    assert args[args.index('--network') + 1] == 'none'
    assert not any(
        'setup-db' in arg or '/principal-role/identity.pem' in arg or '/worker-authority-custody/' in arg
        for arg in args
    )
    assert qualify_publication_role(bound, reservation, role, 'd' * 64, env, row, phase=phase)
    if role == 'writer':
        native = deepcopy(row)
        native['HostConfig']['CapAdd'] = ['CAP_DAC_OVERRIDE']
        for mount in native['HostConfig']['Mounts']:
            if mount['Target'] == '/run/kaori/combined-authority-writer':
                mount.pop('ReadOnly')
        assert qualify_publication_role(bound, reservation, role, 'd' * 64, env, native, phase=phase)
        for mount in native['HostConfig']['Mounts']:
            if mount['Target'] == '/run/kaori/combined-authority-writer':
                mount['ReadOnly'] = None
        assert not qualify_publication_role(bound, reservation, role, 'd' * 64, env, native, phase=phase)
    drift = deepcopy(row)
    drift['Mounts'][0]['RW'] = True
    assert not qualify_publication_role(bound, reservation, role, 'd' * 64, env, drift, phase=phase)
    drift = deepcopy(row)
    drift['HostConfig']['CapAdd'] = ['SYS_ADMIN']
    assert not qualify_publication_role(bound, reservation, role, 'd' * 64, env, drift, phase=phase)


@pytest.mark.parametrize('phase', ['created', 'running', 'exited'])
def test_lifecycle_observer_exact_readonly_public_identity_and_no_socket(expected, phase):
    from scripts.devcontainer.worker_combined_technical_lifecycle_role import (
        lifecycle_role_args,
        qualify_lifecycle_role,
    )

    bound, reservation, fp = expected
    pin = '9' * 64
    gate = 'sha256:' + '1' * 64
    args = lifecycle_role_args(bound, reservation, broker_pin=pin, gate_image=gate)
    row, env = inspection(
        bound,
        reservation,
        fp,
        'observer',
        phase,
        args_fn=lambda b, r, f, k: lifecycle_role_args(b, r, broker_pin=pin, gate_image=gate),
    )
    assert qualify_lifecycle_role(bound, reservation, 'd' * 64, env, row, broker_pin=pin, gate_image=gate, phase=phase)
    assert args[args.index('--network') + 1] == 'none'
    assert any('/observer/identity.pem' in x and 'readonly' in x for x in args)
    assert any('/combined-broker-public/public.pem' in x and 'readonly' in x for x in args)
    assert not any(
        'setup-db' in x
        or 'docker.sock' in x
        or 'ssh-material-broker/identity.pem' in x
        or '/worker-authority-custody/' in x
        for x in args
    )
    drift = deepcopy(row)
    drift['Config']['Labels']['kaori.combined.decision-role'] = 'measurement'
    assert not qualify_lifecycle_role(
        bound, reservation, 'd' * 64, env, drift, broker_pin=pin, gate_image=gate, phase=phase
    )


@pytest.mark.parametrize('phase', ['created', 'running', 'exited'])
def test_registry_role_public_tools_only_and_exact_provenance_identity(expected, phase):
    from scripts.devcontainer.worker_combined_technical_registry_role import qualify_registry_role, registry_args

    bound, reservation, fp = expected
    args = registry_args(bound, reservation, '1' * 64, '2' * 64, release_digest='e' * 64)
    row, env = inspection(
        bound,
        reservation,
        fp,
        'provenance',
        phase,
        args_fn=lambda b, r, f, k: registry_args(b, r, '1' * 64, '2' * 64, release_digest='e' * 64),
    )
    assert qualify_registry_role(
        bound,
        reservation,
        'd' * 64,
        env,
        row,
        worker_nonce='1' * 64,
        ee_nonce='2' * 64,
        release_digest='e' * 64,
        phase=phase,
    )
    from scripts.devcontainer.worker_combined_technical_public_release import release_volume_name

    assert args[args.index('--network') + 1] == 'bridge'
    assert args[-1] == 'e' * 64
    tool = next(x for x in args if 'target=/run/kaori/evidence-tools,' in x)
    from scripts.devcontainer.worker_combined_technical_public_tools import tools_volume_name

    assert tool == (
        f'type=volume,source={tools_volume_name(bound.project, reservation.nonce)},'
        'target=/run/kaori/evidence-tools,volume-nocopy,readonly'
    )
    assert tools_volume_name(bound.project, reservation.nonce) != release_volume_name(bound.project, reservation.nonce)
    assert not any('type=bind,' in arg and '/.devcontainer' in arg for arg in args)
    assert all(
        f'type=volume,source={release_volume_name(bound.project, reservation.nonce)},'
        f'target=/workspace/kaori/.devcontainer/{name},volume-subpath={name},volume-nocopy,readonly' in args
        for name in ('automation-worker-image', 'automation-worker-release.json')
    )
    assert any('/provenance/identity.pem' in x and 'readonly' in x for x in args)
    assert not any(
        'setup-db' in x
        or 'ssh-material-broker/identity.pem' in x
        or 'docker.sock' in x
        or 'worker-authority-custody/' in x
        for x in args
    )
    drift = deepcopy(row)
    drift['Config']['Labels']['kaori.combined.lifecycle-role'] = 'observer'
    assert not qualify_registry_role(
        bound,
        reservation,
        'd' * 64,
        env,
        drift,
        worker_nonce='1' * 64,
        ee_nonce='2' * 64,
        release_digest='e' * 64,
        phase=phase,
    )


@pytest.mark.parametrize('role', ['key-reviewer', 'measurement-custody'])
def test_split_receipt_role_identity_cannot_qualify_as_legacy(expected, role):
    bound, reservation, fp = expected

    def args_fn(*args):
        return service.prepared_role_args(*args, split_receipt=True)

    row, env = inspection(bound, reservation, fp, role, 'running', args_fn=args_fn)
    assert row['Config']['Cmd'][-1] == 'split-receipt-v1'
    assert service.qualify_prepared_role(
        bound, reservation, fp, role, 'd' * 64, env, row, phase='running', split_receipt=True
    )
    assert not service.qualify_prepared_role(bound, reservation, fp, role, 'd' * 64, env, row, phase='running')
    legacy, env = inspection(bound, reservation, fp, role, 'running')
    assert not service.qualify_prepared_role(
        bound, reservation, fp, role, 'd' * 64, env, legacy, phase='running', split_receipt=True
    )
