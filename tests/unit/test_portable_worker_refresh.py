import pytest

from scripts.devcontainer.portable_worker_refresh import refresh_worker_only

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
PIN = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'b' * 64
IMAGE = 'sha256:' + 'c' * 64


def metadata(service, *, candidate=False, started='2026-12-20T13:44:08Z'):
    return {
        'Id': ('f' if candidate else 'd' if service == 'workspace' else 'e') * 64,
        'Image': IMAGE if candidate else 'sha256:' + 'a' * 64,
        'State': {'Running': True, 'Restarting': False, 'StartedAt': started},
        'HostConfig': {'Privileged': False, 'PortBindings': {}},
        'Config': {
            'Labels': {'com.docker.compose.project': PROJECT, 'com.docker.compose.service': service},
            'Env': ['AUTOMATION_EXECUTION_ENABLED=false'],
            'User': '1000:1000',
        },
        'Mounts': [{'Type': 'volume', 'RW': False, 'Destination': '/run/kaori/startup/example.json'}],
    }


@pytest.mark.parametrize(
    'case', ['valid', 'already_new', 'busy', 'invalid_pin', 'privileged', 'changed_web', 'wrong_image']
)
def test_refresh_never_targets_the_editor_or_dependencies(case):
    calls = []
    checks = []
    data = {service: [metadata(service)] for service in ('workspace', 'automation-worker')}
    if case == 'already_new':
        data['automation-worker'] = [metadata('automation-worker', candidate=True)]
    if case == 'privileged':
        data['automation-worker'][0]['HostConfig']['Privileged'] = True

    def compose(argv):
        calls.append(argv)
        data['automation-worker'] = [metadata('automation-worker', candidate=case != 'wrong_image')]
        if case == 'changed_web':
            data['workspace'][0]['State']['StartedAt'] = '2026-12-20T13:44:30Z'
        return 0

    args = dict(
        project=PROJECT,
        pin=PIN if case != 'invalid_pin' else 'latest',
        expected_image=IMAGE,
        inspect=data.__getitem__,
        check_cache=checks.append,
        compose_call=compose,
        confirmed_idle=lambda _: case != 'busy',
    )
    if case in ('valid', 'already_new'):
        assert refresh_worker_only(**args) is (case == 'valid')
    else:
        with pytest.raises(ValueError):
            refresh_worker_only(**args)
    if case in ('valid', 'changed_web', 'wrong_image'):
        assert calls == [
            ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--force-recreate', 'automation-worker']
        ]
        assert checks == [PIN]
    else:
        assert not calls


def test_same_image_parser_config_drift_recreates_only_worker():
    data = {
        service: [metadata(service, candidate=(service == 'automation-worker'))]
        for service in ('workspace', 'automation-worker')
    }
    calls = []

    def compose(argv):
        calls.append(argv)
        refreshed = metadata('automation-worker', candidate=True)
        refreshed['Id'] = '1' * 64
        refreshed['Config']['Env'].append('KAORI_LOCAL_INVENTORY_PARSER_REVIEW=1')
        data['automation-worker'] = [refreshed]
        return 0

    kwargs = dict(
        project=PROJECT,
        pin=PIN,
        expected_image=IMAGE,
        inspect=data.__getitem__,
        check_cache=lambda _: None,
        compose_call=compose,
        confirmed_idle=lambda _: True,
        require_parser=True,
    )
    assert refresh_worker_only(**kwargs) is True
    assert len(calls) == 1 and calls[0][-1] == 'automation-worker'
    assert refresh_worker_only(**kwargs) is False


def test_installed_publisher_allows_only_qualified_worker_refresh():
    from pathlib import Path

    lifecycle = (Path(__file__).resolve().parents[2] / 'scripts/devcontainer/lifecycle.sh').read_text()
    gate = lifecycle.split('require_installed() {', 1)[1].split('incomplete upgrade or recovery', 1)[0]
    assert 'doctor|worker-refresh|inventory-publisher-stage|' in gate
    assert 'incomplete publisher workspace switch' in gate
    branch = lifecycle.split('  worker-refresh)\n', 1)[1].split('\n    ;;', 1)[0]
    assert branch.index('require_clean') < branch.index('read_verified_publisher_runtime_source')
    assert branch.index('read_verified_publisher_runtime_source') < branch.index('portable_worker_refresh')


@pytest.fixture(autouse=True)
def no_live_console_discovery(monkeypatch):
    from scripts.devcontainer import portable_worker_refresh as refresh

    monkeypatch.setattr(refresh, 'console_authority_available', lambda _: False, raising=False)


def _console_metadata(record, *, defect=None):
    target = '/run/kaori/ssh-trust-authority'
    name = PROJECT + '-ssh-trust-authority'
    actual = {
        'Type': 'volume',
        'Name': name,
        'Destination': target,
        'Driver': 'local',
        'RW': False,
    }
    configured = {
        'Type': 'volume',
        'Source': name,
        'Target': target,
        'ReadOnly': True,
        'VolumeOptions': {'NoCopy': True},
    }
    if defect == 'wrong_source':
        actual['Name'] = configured['Source'] = 'different-authority'
    elif defect == 'rw':
        actual['RW'] = True
        configured['ReadOnly'] = False
    elif defect == 'copy':
        configured['VolumeOptions']['NoCopy'] = False
    elif defect == 'subpath':
        configured['VolumeOptions']['Subpath'] = 'other'
    elif defect == 'wrong_driver':
        actual['Driver'] = 'other'
    elif defect == 'configured_only':
        record['HostConfig']['Mounts'] = [configured]
        return
    elif defect == 'actual_only':
        record['Mounts'].append(actual)
        return
    record['HostConfig']['Mounts'] = [configured]
    record['Mounts'].append(actual)
    if defect == 'duplicate':
        record['Mounts'].append(actual.copy())
    elif defect == 'shadow':
        record['Mounts'].append({'Type': 'volume', 'RW': False, 'Destination': target + '/child'})


@pytest.mark.parametrize(
    'case',
    [
        'attach',
        'current',
        'busy',
        'post_missing',
        'post_wrong',
        'absent',
        'wrong_source',
        'rw',
        'copy',
        'subpath',
        'wrong_driver',
        'configured_only',
        'actual_only',
        'duplicate',
        'shadow',
        'unqualified',
        'disappears_before',
        'appears_before',
        'disappears_after',
        'workspace_wrong',
        'workspace_changed',
    ],
)
def test_console_authority_mount_drift_is_qualified_and_worker_only(case, monkeypatch):
    from scripts.devcontainer import portable_worker_refresh as refresh

    data = {
        'workspace': [metadata('workspace')],
        'automation-worker': [metadata('automation-worker', candidate=True)],
    }
    before = data['automation-worker'][0]
    before['Config']['Env'].append('KAORI_LOCAL_INVENTORY_PARSER_REVIEW=1')
    if case not in ('absent', 'unqualified', 'appears_before'):
        _console_metadata(data['workspace'][0], defect='wrong_source' if case == 'workspace_wrong' else None)
    defects = (
        'wrong_source',
        'rw',
        'copy',
        'subpath',
        'wrong_driver',
        'configured_only',
        'actual_only',
        'duplicate',
        'shadow',
    )
    if case in ('current', 'absent', 'unqualified', *defects):
        _console_metadata(before, defect=case if case in defects else None)
    observations = []
    calls = []

    def available(project):
        assert project == PROJECT
        observations.append(project)
        if case == 'unqualified':
            raise RuntimeError('console authority volume is not operator-qualified')
        if case == 'absent':
            return False
        if case == 'disappears_before':
            return len(observations) == 1
        if case == 'appears_before':
            return len(observations) > 1
        if case == 'disappears_after':
            return len(observations) < 3
        return True

    monkeypatch.setattr(refresh, 'console_authority_available', available, raising=False)

    def compose(argv):
        calls.append(argv)
        replacement = metadata('automation-worker', candidate=True)
        replacement['Id'] = '1' * 64
        replacement['Config']['Env'].append('KAORI_LOCAL_INVENTORY_PARSER_REVIEW=1')
        if case != 'post_missing':
            _console_metadata(replacement, defect='wrong_source' if case == 'post_wrong' else None)
        data['automation-worker'] = [replacement]
        if case == 'workspace_changed':
            data['workspace'][0]['Mounts'] = []
            data['workspace'][0]['HostConfig']['Mounts'] = []
        return 0

    kwargs = dict(
        project=PROJECT,
        pin=PIN,
        expected_image=IMAGE,
        inspect=data.__getitem__,
        check_cache=lambda _: None,
        compose_call=compose,
        confirmed_idle=lambda _: case != 'busy',
        require_parser=True,
    )
    if case in ('attach', 'current'):
        assert refresh_worker_only(**kwargs) is (case == 'attach')
        if case == 'attach':
            assert refresh_worker_only(**kwargs) is False
    else:
        with pytest.raises((ValueError, RuntimeError)):
            refresh_worker_only(**kwargs)

    if case in ('attach', 'post_missing', 'post_wrong', 'disappears_after', 'workspace_changed'):
        assert calls == [
            ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--force-recreate', 'automation-worker']
        ]
    else:
        assert not calls


@pytest.mark.parametrize('case', ['valid', 'absent', 'wrong_label', 'wrong_driver', 'options'])
def test_worker_uses_canonical_external_volume_qualification(case, monkeypatch):
    import json
    import subprocess
    from types import SimpleNamespace

    from scripts.devcontainer import portable_worker_refresh as refresh
    from scripts.devcontainer.portable_docker import TransportRefusal, console_authority_available

    name = PROJECT + '-ssh-trust-authority'
    volume = {
        'Name': name,
        'Driver': 'local',
        'Options': None,
        'Labels': {'org.kaori.ssh-trust-authority.project': PROJECT},
    }
    if case == 'wrong_label':
        volume['Labels'] = {'org.kaori.ssh-trust-authority.project': 'wrong'}
    elif case == 'wrong_driver':
        volume['Driver'] = 'wrong'
    elif case == 'options':
        volume['Options'] = {'device': 'wrong'}

    def run(args, **_):
        if args[:3] == ['docker', 'volume', 'ls']:
            return SimpleNamespace(returncode=0, stdout='' if case == 'absent' else name + '\n')
        assert args == ['docker', 'volume', 'inspect', name]
        return SimpleNamespace(returncode=0, stdout=json.dumps([volume]))

    monkeypatch.setattr(subprocess, 'run', run)
    monkeypatch.setattr(refresh, 'console_authority_available', console_authority_available)
    data = {
        'workspace': [metadata('workspace')],
        'automation-worker': [metadata('automation-worker', candidate=True)],
    }
    data['automation-worker'][0]['Config']['Env'].append('KAORI_LOCAL_INVENTORY_PARSER_REVIEW=1')
    calls = []

    def compose(argv):
        calls.append(argv)
        replacement = metadata('automation-worker', candidate=True)
        replacement['Id'] = '1' * 64
        replacement['Config']['Env'].append('KAORI_LOCAL_INVENTORY_PARSER_REVIEW=1')
        _console_metadata(replacement)
        data['automation-worker'] = [replacement]
        return 0

    kwargs = dict(
        project=PROJECT,
        pin=PIN,
        expected_image=IMAGE,
        inspect=data.__getitem__,
        check_cache=lambda _: None,
        compose_call=compose,
        confirmed_idle=lambda _: True,
        require_parser=True,
    )
    if case in ('valid', 'absent'):
        assert refresh_worker_only(**kwargs) is (case == 'valid')
    else:
        with pytest.raises(TransportRefusal, match='not operator-qualified'):
            refresh_worker_only(**kwargs)
    assert len(calls) == int(case == 'valid')
