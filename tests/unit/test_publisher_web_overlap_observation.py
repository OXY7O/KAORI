import pytest

from scripts.devcontainer import inventory_editor_overlap_observation as overlap


@pytest.mark.parametrize('case', ['stable', 'churn', 'gap', 'wall-jump'])
def test_full_window_rejects_changed_identity_or_observation_gap(case):
    time = 0
    seen = 0

    def read():
        nonlocal seen
        seen += 1
        return ('candidate', 'new-key' if case == 'churn' and seen == 33 else 'qualified-key')

    def wait(seconds):
        nonlocal time
        time += 7 if case == 'gap' else seconds

    def wall():
        return 1000 + time + (10 if case == 'wall-jump' and time > 10 else 0)

    if case == 'stable':
        assert overlap._stable_window(read, clock=lambda: time, wall=wall, wait=wait) == (1000, 1060)
        assert seen == 61
    else:
        with pytest.raises(ValueError, match='independently measured'):
            overlap._stable_window(read, clock=lambda: time, wall=wall, wait=wait)


def test_immutable_role_requires_exact_process_and_material():
    project = 'kaori-dev-fresh-vscode-' + '1' * 16
    image = 'sha256:' + '2' * 64
    mount = {
        'Type': 'volume', 'Target': overlap.WEB_BUDGET_OVERLAP_TARGET, 'Source': overlap.VOLUME_KEY,
        'ReadOnly': True, 'VolumeOptions': {'Subpath': f'{project}/{overlap.WEB_BUDGET_OVERLAP_SUBPATH}'},
    }
    record = {
        'Id': '3' * 64, 'Image': image, 'RestartCount': 0,
        'State': {'Pid': 2100, 'StartedAt': '2026-12-22T10:00:01Z', 'Running': True,
                  'Paused': False, 'Restarting': False},
        'HostConfig': {'ReadonlyRootfs': True, 'Privileged': False, 'PortBindings': overlap._PORT,
                       'PublishAllPorts': False, 'Init': True, 'NetworkMode': f'{project}_default', 'Mounts': [mount]},
        'Config': {'Labels': {'com.docker.compose.project': project, 'com.docker.compose.service': 'workspace'},
                   'User': '1000:1000', 'WorkingDir': '/workspace/kaori', 'Cmd': overlap._COMMAND,
                   'Env': [f'{k}={v}' for k, v in overlap._REQUIRED_ENV.items()] + ['REDIS_OPENBAO_VERSION=1']},
    }
    command = ' '.join(overlap._COMMAND)
    top = f'PID PPID COMMAND\n2100 7 /sbin/docker-init -- {command}\n2101 2100 {command}'
    assert overlap._qualify_workspace(record, project=project, image=image, top=top)[0] == record['Id']
    with pytest.raises(ValueError):
        overlap._qualify_workspace(record, project=project, image=image, top=top + '\n2101 stray-process')
    record['HostConfig']['Mounts'].append({'Type': 'volume', 'Target': '/workspace/kaori/app/config'})
    with pytest.raises(ValueError):
        overlap._qualify_workspace(record, project=project, image=image, top=top)



@pytest.mark.parametrize('change', ['valid', 'wrong-password', 'extra-command', 'extra-key', 'denial-missing'])
def test_redis_readback_requires_exact_acl_and_active_positive_and_negative_checks(change):
    import json

    patterns, _ = overlap._budget_key_patterns(b'b' * 32)
    expected = 'a' * 64
    acl = {
        'flags': ['on', 'sanitize-payload'], 'passwords': [expected],
        'commands': ' '.join(sorted(overlap._REDIS_COMMANDS)), 'keys': ' '.join(sorted(patterns)),
        'channels': '', 'selectors': [],
    }
    checks = ['OK'] * 3 + ['This user has no permissions'] * 3
    if change == 'wrong-password':
        acl['passwords'] = ['c' * 64]
    elif change == 'extra-command':
        acl['commands'] += ' +del'
    elif change == 'extra-key':
        acl['keys'] += ' ~*'
    elif change == 'denial-missing':
        checks[-1] = 'OK'
    raw = '\n'.join((json.dumps(acl), *checks))
    if change == 'valid':
        overlap._verify_acl_readback(raw, patterns=patterns, password_sha256=expected)
    else:
        with pytest.raises(ValueError, match='independently measured'):
            overlap._verify_acl_readback(raw, patterns=patterns, password_sha256=expected)
