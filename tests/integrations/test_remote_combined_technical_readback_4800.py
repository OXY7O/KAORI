"""Exact read-only native role snapshot; never discover or mutate ambient roles."""

import json
from copy import deepcopy
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from scripts.devcontainer import worker_combined_technical_docker_readback as service

NONCE = '1' * 64
IDS = ('2' * 64, '3' * 64, '4' * 64, '5' * 64)
LABEL = 'kaori.combined.launch-nonce'


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'unexpected-id',
        'duplicate-id',
        'missing-id',
        'foreign-label',
        'inspect-drift',
        'inspect-label',
        'invalid-expected',
    ],
)
def test_snapshot_requires_exact_label_and_full_ids(fault):
    calls = []
    expected = IDS if fault != 'invalid-expected' else ('latest',)

    def get(path):
        calls.append(path)
        uri = urlsplit(path)
        if uri.path == '/containers/json':
            assert parse_qs(uri.query) == {
                'all': ['1'],
                'filters': [json.dumps({'label': [LABEL + '=' + NONCE]}, separators=(',', ':'))],
            }
            ids = list(IDS)
            if fault == 'unexpected-id':
                ids[-1] = '9' * 64
            elif fault == 'duplicate-id':
                ids[-1] = ids[0]
            elif fault == 'missing-id':
                ids.pop()
            rows = [{'Id': i, 'Labels': {LABEL: NONCE}} for i in ids]
            if fault == 'foreign-label':
                rows[-1]['Labels'][LABEL] = '0' * 64
            return rows
        identifier = uri.path.removeprefix('/containers/').removesuffix('/json')
        assert identifier in IDS and uri.query == ''
        row = {'Id': identifier, 'Config': {'Labels': {LABEL: NONCE}}}
        if fault == 'inspect-drift' and identifier == IDS[-1]:
            row['Id'] = '9' * 64
        if fault == 'inspect-label' and identifier == IDS[-1]:
            row['Config']['Labels'][LABEL] = '0' * 64
        return deepcopy(row)

    if fault is None:
        assert set(service._snapshot(get, NONCE, expected)) == set(IDS)
        assert len(calls) == 5
    else:
        with pytest.raises(ValueError):
            service._snapshot(get, NONCE, expected)
        if fault == 'invalid-expected':
            assert calls == []


def test_socket_reader_is_fixed_get_only_and_strict_http(tmp_path):
    import http.server
    import socketserver
    import threading

    calls = []
    endpoint = '/containers/json?' + urlencode(
        {'all': '1', 'filters': json.dumps({'label': [LABEL + '=' + NONCE]}, separators=(',', ':'))}
    )

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            calls.append(self.path)
            if self.path == '/v1.47' + endpoint:
                raw = b'[]'
                self.send_response(200)
            else:
                raw = b'{}'
                self.send_response(302)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    path = tmp_path / 'engine.sock'
    with socketserver.UnixStreamServer(str(path), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            assert service._get_json(str(path), '1.47', endpoint) == []
            with pytest.raises(ValueError):
                service._get_json(str(path), '1.47', '/containers/' + IDS[0] + '/json')
            with pytest.raises(ValueError):
                service._get_json(str(path), '1.47', '/containers/blocked/json')
            with pytest.raises(ValueError):
                service._get_json(str(path), '1.47', '/images/json')
        finally:
            server.shutdown()
            worker.join(timeout=2)
    assert calls == ['/v1.47' + endpoint, '/v1.47/containers/' + IDS[0] + '/json']


def test_native_reader_refuses_socket_replacement_before_inspect(monkeypatch):
    import os
    import stat
    from types import SimpleNamespace

    inode = 10
    calls = []
    monkeypatch.delenv('DOCKER_HOST', raising=False)
    monkeypatch.delenv('DOCKER_TLS_VERIFY', raising=False)
    monkeypatch.delenv('DOCKER_CERT_PATH', raising=False)

    def socket_info(path):
        assert path == '/var/run/docker.sock'
        return SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_dev=1, st_ino=inode)

    monkeypatch.setattr(service, 'os', SimpleNamespace(stat=socket_info, getenv=os.getenv))

    def docker(*args):
        if args == ('context', 'show'):
            return 'default'
        if args == ('context', 'inspect', 'default'):
            return json.dumps([{'Name': 'default', 'Endpoints': {'docker': {'Host': 'unix:///var/run/docker.sock'}}}])
        assert args == ('version', '--format', '{{.Server.APIVersion}}')
        return '1.47'

    reader = service.NativeRoleReadback(docker, NONCE)
    monkeypatch.setattr(service, '_get_json', lambda *a: calls.append(a) or [])
    inode = 11
    with pytest.raises(ValueError):
        reader.snapshot(IDS)
    assert calls == []


def test_snapshot_reads_four_independent_ids_in_parallel():
    """No stale cache: every fixed role is inspected within each live snapshot."""
    from threading import Barrier

    simultaneous = Barrier(4)

    def get(path):
        if path.startswith('/containers/json?'):
            return [{'Id': i, 'Labels': {LABEL: NONCE}} for i in IDS]
        identifier = path.removeprefix('/containers/').removesuffix('/json')
        assert identifier in IDS
        simultaneous.wait(timeout=1)
        return {'Id': identifier, 'Config': {'Labels': {LABEL: NONCE}}}

    assert set(service._snapshot(get, NONCE, IDS)) == set(IDS)
