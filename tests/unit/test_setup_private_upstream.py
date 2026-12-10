"""Private upstream handoff is a read-only exact-target observation."""

import json
import subprocess
from unittest.mock import Mock

import pytest

from scripts.setup import private_upstream

TARGET = 'kaori-app-uat-example'


@pytest.mark.parametrize(
    ('running', 'project', 'service', 'network', 'expected'),
    [
        (True, TARGET, 'web', {'IPAddress': '172.22.0.8'}, '172.22.0.8'),
        (False, TARGET, 'web', {'IPAddress': '172.22.0.8'}, ''),
        (True, 'other', 'web', {'IPAddress': '172.22.0.8'}, ''),
        (True, TARGET, 'worker', {'IPAddress': '172.22.0.8'}, ''),
        (True, TARGET, 'web', None, ''),
        (True, TARGET, 'web', {'IPAddress': '127.0.0.1'}, ''),
        (True, TARGET, 'web', {'IPAddress': 'invalid'}, ''),
    ],
)
def test_observe_only_running_target_web(monkeypatch, running, project, service, network, expected):
    inspect = Mock(return_value='\n'.join(json.dumps(x) for x in (running, project, service, network)))
    monkeypatch.setattr(private_upstream.subprocess, 'check_output', inspect)
    assert private_upstream.observe(TARGET) == {'ip': expected, 'port': 5000, 'network': TARGET}
    assert inspect.call_args.args[0][-1] == TARGET + '-web-1'


def test_cloud_private_upstream_observes_only_permanent_web(monkeypatch):
    target = 'kaori-app-cloud'
    inspect = Mock(
        return_value='\n'.join(
            json.dumps(x)
            for x in (
                True,
                target,
                'web',
                {'IPAddress': '172.22.0.8'},
            )
        )
    )
    monkeypatch.setattr(private_upstream.subprocess, 'check_output', inspect)
    assert private_upstream.observe(target) == {'ip': '172.22.0.8', 'port': 5000, 'network': target}
    assert inspect.call_args.args[0][-1] == target + '-web-1'


def test_inspection_failure_does_not_invent_address(monkeypatch):
    monkeypatch.setattr(
        private_upstream.subprocess, 'check_output', Mock(side_effect=subprocess.CalledProcessError(1, 'docker'))
    )
    assert private_upstream.observe(TARGET)['ip'] == ''


def test_invalid_target_never_runs_docker(monkeypatch):
    inspect = Mock()
    monkeypatch.setattr(private_upstream.subprocess, 'check_output', inspect)
    with pytest.raises(ValueError):
        private_upstream.observe('../other')
    inspect.assert_not_called()


@pytest.mark.parametrize(
    ('hostname', 'url'),
    [
        ('kaori.company.net', 'https://kaori.company.net/'),
        ('kaori-app-uat-example.invalid', ''),
        ('172.22.0.8', ''),
        ('https://wrong.test', ''),
    ],
)
def test_cli_access_link_is_not_private_upstream(monkeypatch, capsys, hostname, url):
    monkeypatch.setattr(
        private_upstream,
        'observe',
        lambda target: {
            'ip': '172.22.0.8',
            'port': 5000,
            'network': target,
        },
    )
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


@pytest.mark.parametrize(
    ('target', 'port'),
    [
        ('../other', '5501'),
        (TARGET, '80'),
        (TARGET, '65536'),
        (TARGET, '05501'),
    ],
)
def test_local_probe_rejects_invalid_identity_before_network(monkeypatch, target, port):
    connection = Mock()
    monkeypatch.setattr(private_upstream, 'HTTPSConnection', connection)
    with pytest.raises(ValueError):
        private_upstream.local_access(target, port)
    connection.assert_not_called()


@pytest.mark.parametrize(
    ('status', 'body', 'ready'),
    [
        (200, b'{"status":"ready","database":"ok","redis":"ok"}', True),
        (200, b'{"status":"ready","database":"down","redis":"ok"}', False),
        (302, b'', False),
        (500, b'', False),
    ],
)
def test_local_probe_requires_exact_ca_and_readiness(monkeypatch, status, body, ready):
    from types import SimpleNamespace

    info = SimpleNamespace(st_uid=0, st_mode=0o100644, st_nlink=1, st_size=100)
    from unittest.mock import MagicMock

    path = MagicMock()
    path.lstat.return_value = info
    path.resolve.return_value = path
    path.parents = []
    path.read_text.return_value = 'certificate'
    path.__str__ = Mock(return_value='/opt/kaori/targets/example/local-ca.crt')
    root = MagicMock()
    root.__truediv__.return_value.__truediv__.return_value = path
    monkeypatch.setattr(private_upstream, 'Path', lambda *_args: root)
    monkeypatch.setattr(private_upstream.ssl, 'PEM_cert_to_DER_cert', lambda _pem: b'public-cert')
    context = Mock()
    make_context = Mock(return_value=context)
    monkeypatch.setattr(private_upstream.ssl, 'create_default_context', make_context)
    connection = Mock()
    connection.getresponse.return_value.status = status
    connection.getresponse.return_value.read.return_value = body
    make_connection = Mock(return_value=connection)
    monkeypatch.setattr(private_upstream, 'HTTPSConnection', make_connection)
    result = private_upstream.local_access(TARGET, '5501')
    assert result['ready'] is ready
    make_context.assert_called_once_with(cafile=str(path))
    make_connection.assert_called_once_with('127.0.0.1', 5501, context=context, timeout=3)
    connection.request.assert_called_once_with('GET', '/health/ready', headers={'Host': 'localhost:5501'})
    connection.close.assert_called_once()
