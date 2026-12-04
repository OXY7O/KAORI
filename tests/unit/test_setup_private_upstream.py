"""Private upstream handoff is a read-only exact-target observation."""
import json
import subprocess
from unittest.mock import Mock

import pytest

from scripts.setup import private_upstream

TARGET = 'kaori-app-uat-example'


@pytest.mark.parametrize(('running', 'project', 'service', 'network', 'expected'), [
    (True, TARGET, 'web', {'IPAddress': '172.22.0.8'}, '172.22.0.8'),
    (False, TARGET, 'web', {'IPAddress': '172.22.0.8'}, ''),
    (True, 'other', 'web', {'IPAddress': '172.22.0.8'}, ''),
    (True, TARGET, 'worker', {'IPAddress': '172.22.0.8'}, ''),
    (True, TARGET, 'web', None, ''),
    (True, TARGET, 'web', {'IPAddress': '127.0.0.1'}, ''),
    (True, TARGET, 'web', {'IPAddress': 'invalid'}, ''),
])
def test_observe_only_running_target_web(monkeypatch, running, project, service, network, expected):
    inspect = Mock(return_value='\n'.join(json.dumps(x) for x in (running, project, service, network)))
    monkeypatch.setattr(private_upstream.subprocess, 'check_output', inspect)
    assert private_upstream.observe(TARGET) == {'ip': expected, 'port': 5000, 'network': TARGET}
    assert inspect.call_args.args[0][-1] == TARGET + '-web-1'


def test_inspection_failure_does_not_invent_address(monkeypatch):
    monkeypatch.setattr(private_upstream.subprocess, 'check_output',
                        Mock(side_effect=subprocess.CalledProcessError(1, 'docker')))
    assert private_upstream.observe(TARGET)['ip'] == ''


def test_invalid_target_never_runs_docker(monkeypatch):
    inspect = Mock()
    monkeypatch.setattr(private_upstream.subprocess, 'check_output', inspect)
    with pytest.raises(ValueError):
        private_upstream.observe('../other')
    inspect.assert_not_called()

@pytest.mark.parametrize(('hostname', 'url'), [
    ('kaori.company.net', 'https://kaori.company.net/'),
    ('kaori-app-uat-example.invalid', ''),
    ('172.22.0.8', ''),
    ('https://wrong.test', ''),
])
def test_cli_access_link_is_not_private_upstream(monkeypatch, capsys, hostname, url):
    monkeypatch.setattr(private_upstream, 'observe', lambda target: {
        'ip': '172.22.0.8', 'port': 5000, 'network': target,
    })
    monkeypatch.setattr(private_upstream.sys, 'argv', ['private_upstream', TARGET, '--hostname', hostname])
    private_upstream.main()
    output = capsys.readouterr().out
    assert 'Reverse proxy upstream (not a browser address)' in output
    assert '172.22.0.8' in output
    if url:
        assert f'Open KAORI: {url}' in output
        assert 'not verified' in output
    else:
        assert 'No browser URL is available' in output
        assert 'Open KAORI:' not in output
