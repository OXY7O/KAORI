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
            'Env': ['AUTOMATION_EXECUTION_ENABLED=false'], 'User': '1000:1000',
        },
        'Mounts': [{'Type': 'volume', 'RW': False}],
    }


@pytest.mark.parametrize('case', ['valid', 'already_new', 'busy', 'invalid_pin', 'privileged', 'changed_web', 'wrong_image'])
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

    args = dict(project=PROJECT, pin=PIN if case != 'invalid_pin' else 'latest', expected_image=IMAGE,
                inspect=data.__getitem__, check_cache=checks.append, compose_call=compose,
                confirmed_idle=lambda _: case != 'busy')
    if case in ('valid', 'already_new'):
        assert refresh_worker_only(**args) is (case == 'valid')
    else:
        with pytest.raises(ValueError):
            refresh_worker_only(**args)
    if case in ('valid', 'changed_web', 'wrong_image'):
        assert calls == [['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--force-recreate', 'automation-worker']]
        assert checks == [PIN]
    else:
        assert not calls


def test_same_image_parser_config_drift_recreates_only_worker():
    data = {service: [metadata(service, candidate=(service == 'automation-worker'))]
            for service in ('workspace', 'automation-worker')}
    calls = []

    def compose(argv):
        calls.append(argv)
        refreshed = metadata('automation-worker', candidate=True)
        refreshed['Id'] = '1' * 64
        refreshed['Config']['Env'].append('KAORI_LOCAL_INVENTORY_PARSER_REVIEW=1')
        data['automation-worker'] = [refreshed]
        return 0

    kwargs = dict(project=PROJECT, pin=PIN, expected_image=IMAGE, inspect=data.__getitem__,
                  check_cache=lambda _: None, compose_call=compose, confirmed_idle=lambda _: True,
                  require_parser=True)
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
