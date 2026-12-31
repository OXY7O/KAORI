import json
from http.client import HTTPConnection
from pathlib import Path
from subprocess import CompletedProcess
from threading import Thread
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit

import pytest

from scripts.devcontainer import fresh_native_custody_installer_ui as ui


def test_browser_selection_exact_approval_and_cross_origin_refusal():
    with ui.InstallerUI() as wizard:
        thread = Thread(target=wizard.server.serve_forever, daemon=True)
        thread.start()
        try:
            url = urlsplit(wizard.url)
            connection = HTTPConnection(url.hostname, url.port, timeout=3)

            def get(path, cookie=None, host=None):
                headers = {}
                if cookie:
                    headers['Cookie'] = cookie
                if host:
                    headers['Host'] = host
                connection.request('GET', path, headers=headers)
                response = connection.getresponse()
                return response.status, response.getheaders(), response.read()

            def post(fields, cookie, origin=None):
                headers = {'Content-Type': 'application/x-www-form-urlencoded',
                           'Cookie': cookie, 'Origin': origin or wizard.origin}
                connection.request('POST', '/', urlencode(fields), headers)
                response = connection.getresponse()
                return response.status, response.read()

            assert get('/')[0] == 403
            assert get(url.path, host='foreign.invalid')[0] == 403
            code, headers, _ = get(url.path)
            assert code == 303
            cookie = dict(headers)['Set-Cookie'].split(';')[0]
            assert 'HttpOnly' in dict(headers)['Set-Cookie']
            assert get(url.path)[0] == 403
            assert b'Prepare Managed Infrastructure Automation' in get('/', cookie)[2]
            assert post({'csrf': wizard.csrf, 'action': 'prepare'}, cookie, 'https://foreign.invalid')[0] == 403
            assert post({'csrf': 'bad', 'action': 'prepare'}, cookie)[0] == 403
            assert post({'csrf': wizard.csrf, 'action': 'prepare'}, cookie)[0] == 303
            assert wizard.decision == 'prepare'
            assert post({'csrf': wizard.csrf, 'action': 'prepare'}, cookie)[0] == 409
            wizard.await_exact('a' * 64)
            assert b'Approve Setup' in get('/', cookie)[2]
            assert post({'csrf': wizard.csrf, 'action': 'approve', 'fingerprint': 'b' * 64}, cookie)[0] == 409
            assert wizard.approved is None
            assert post({'csrf': wizard.csrf, 'action': 'approve', 'fingerprint': 'a' * 64}, cookie)[0] == 303
            assert wizard.approved == 'a' * 64
            assert post({'csrf': wizard.csrf, 'action': 'approve', 'fingerprint': 'a' * 64}, cookie)[0] == 409
        finally:
            wizard.server.shutdown()
            thread.join(timeout=3)


def test_selection_choice_is_only_for_fresh_install():
    source = Path('.devcontainer/initialize-portable.py').read_text()
    assert 'run_fresh_owner_installer' in source
    assert "action == 'install' and sys.platform.startswith('linux')" in source


def test_only_selected_public_mounts_and_exact_native_workspace(monkeypatch):
    from scripts.devcontainer import fresh_native_custody_host_exchange as host
    from scripts.devcontainer import fresh_native_custody_portable_launch as launch

    identity = 'a' * 64
    project = 'kaori-dev-fresh-vscode-' + identity[:16]
    source = 'b' * 40
    image = 'sha256:' + 'c' * 64
    workspace = 'sha256:' + 'd' * 64
    nonce = 'e' * 32
    folder = Path('/home/fixture/.kaori-fresh-owner-exchanges/kaori-fresh-owner-' + nonce)
    session = host.Session(identity, source, nonce, folder, Path('/private/custody'), bytes(32), b'public')
    args = host._mounts_for_session(['run', image, project, identity, 'install'], image, session)
    assert args[-4:] == [image, project, identity, 'install']
    mounts = [args[i + 1] for i, item in enumerate(args) if item == '--mount']
    assert len(mounts) == 2
    assert not any('/private/custody' in m for m in mounts)
    assert 'readonly' in mounts[1] and 'root.pub' in mounts[1]
    with pytest.raises(ValueError):
        host._mounts_for_session(['run', image, project, identity, 'start'], image, session)

    value = SimpleNamespace(binding=SimpleNamespace(project=project, source=source, image=workspace))
    state = {'operator': 'f' * 64, 'workspace': workspace, 'network': project, 'exchanged': str(folder), 'checkout': '/home/fixture/KAORI'}
    calls = []
    records = [{'Destination': '/workspace/kaori', 'Type': 'bind', 'RW': True, 'Source': '/home/fixture/KAORI'},
               {'Destination': '/run/kaori/fresh-owner-exchange', 'Type': 'bind', 'RW': True, 'Source': str(folder)},
               {'Destination': '/run/kaori/fresh-installer-owner.pub', 'Type': 'volume', 'RW': False,
                'Name': project + '-issuer-authority'}]
    def docker(context, args, **kwargs):
        assert context == 'fixture'
        calls.append(args)
        if args[0] == 'inspect' and args[-1].startswith('kaori-portable-operator-'):
            records[1]['Source'] = state['exchanged']
            records[0]['Source'] = state['checkout']
            output = state['operator'] + '|' + image + '|true|' + json.dumps(records)
        elif args[0] == 'ps':
            output = '7' * 64
        elif args[0] == 'inspect':
            output = state['workspace'] + '|true|' + project + '|workspace'
        elif args[0] == 'network':
            output = state['network']
        else:
            output = 'native-inspection'
        return CompletedProcess(args, 0, stdout=output.encode(), stderr=b'')

    # The command is already independently qualified by launcher parity tests.
    monkeypatch.setattr(launch, "job_command", lambda value, checkout, phase: ['native', checkout, phase])
    seen = []
    assert host._inspect_live(docker, 'fixture', session, value, image, seen, ('/home/fixture/KAORI', str(folder))) == b'native-inspection'
    assert seen == ['f' * 64]
    for field, changed in (('workspace', 'sha256:' + '9' * 64), ('network', 'foreign'),
                           ('exchanged', '/foreign/kaori-fresh-owner-' + nonce),
                               ('checkout', '/foreign/KAORI'),
                           ('operator', '1' * 64)):
        old = state[field]
        state[field] = changed
        count = sum(row[0] == 'native' for row in calls)
        with pytest.raises(ValueError):
            host._inspect_live(docker, 'fixture', session, value, image, seen, ('/home/fixture/KAORI', str(folder)))
        assert sum(row[0] == 'native' for row in calls) == count
        state[field] = old


@pytest.mark.parametrize('observed', [42, 43, 0])
def test_actual_supervisor_never_signs_when_skipped_or_existing(monkeypatch, tmp_path, observed):
    from scripts.devcontainer import fresh_native_custody_host_exchange as host

    identity, source = 'a' * 64, 'b' * 40
    calls = []
    def preflight():
        return 'fixture', '/var/run/docker.sock', identity, source

    monkeypatch.setattr(host.os, 'getuid', lambda: 1000)
    monkeypatch.setattr(host.os, 'getgid', lambda: 1000)
    monkeypatch.setattr(host.subprocess, 'run', lambda *args, **kwargs: CompletedProcess(args, 0, stdout=b''))
    monkeypatch.setattr(host, '_open_browser', lambda url: calls.append('browser'))

    class SkipUI:
        decision = 'skip'
        url = 'http://127.0.0.1:1234/open/test'

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def wait(self, predicate, _deadline):
            return predicate()

    monkeypatch.setattr(ui, 'InstallerUI', SkipUI)
    monkeypatch.setattr(host, 'start_selection', lambda *args, **kwargs: pytest.fail('Unexpected owner signing'))
    def docker(_context, args):
        calls.append(args[-1])
        return CompletedProcess(args, observed if args[-1] == 'observe' else 0)

    kwargs = dict(context='fixture', socket_source='/var/run/docker.sock', identity=identity, source=source,
                  image='fixture', checkout=tmp_path, preflight=preflight, docker=docker,
                  operator_args=lambda *args: ['run', args[-1]])
    if observed == 42:
        assert host.run_fresh_owner_installer(**kwargs) == 0
        assert calls == ['observe', 'browser', 'observe', 'install']
    else:
        with pytest.raises(ValueError):
            host.run_fresh_owner_installer(**kwargs)
        assert calls == ['observe']


def test_host_qualifies_daemon_translated_binds_with_owned_never_started_probe(monkeypatch, tmp_path):
    from scripts.devcontainer import fresh_native_custody_host_exchange as host
    identity, nonce = 'a' * 64, 'e' * 32
    image = 'sha256:' + 'c' * 64
    checkout = tmp_path / 'KAORI'
    checkout.mkdir()
    exchange = tmp_path / ('kaori-fresh-owner-' + nonce)
    exchange.mkdir()
    session = host.Session(identity, 'b' * 40, nonce, exchange, tmp_path / 'private', bytes(32), b'public')
    cid = 'f' * 64
    daemon_checkout = '/desktop/independent/KAORI'
    daemon_exchange = '/desktop/independent/' + exchange.name
    calls = []
    name = 'kaori-fresh-owner-bind-' + nonce
    def docker(context, args, **kwargs):
        calls.append(args)
        assert context == 'fixture'
        if args[0] == 'create':
            assert '--network' in args and args[args.index('--network') + 1] == 'none'
            assert '--read-only' in args and '--pull' in args
            assert any('source=' + str(checkout) + ',target=/workspace/kaori,readonly' in raw for raw in args)
            assert any('source=' + str(exchange) + ',target=/run/kaori/fresh-owner-exchange,readonly' in raw for raw in args)
            raw = cid
        elif args[0] == 'inspect':
            assert args[-1] == cid
            mounts = [
                {'Source': daemon_checkout, 'Destination': '/workspace/kaori', 'Type': 'bind', 'RW': False},
                {'Source': daemon_exchange, 'Destination': '/run/kaori/fresh-owner-exchange', 'Type': 'bind', 'RW': False},
            ]
            raw = '|'.join((cid, image, '/' + name, 'created', nonce, json.dumps(mounts)))
        elif args[0] == 'rm':
            assert args == ['rm', cid]
            raw = cid
        else:
            pytest.fail('Probe must never start or execute anything')
        return CompletedProcess(args, 0, stdout=raw.encode(), stderr=b'')

    expected = host._qualify_daemon_binds(docker, 'fixture', checkout, session, image)
    assert expected == (daemon_checkout, daemon_exchange)
    assert [row[0] for row in calls] == ['create', 'inspect', 'rm']

def test_selected_stock_supervisor_shows_hold_without_legacy_child(monkeypatch,tmp_path):
    import re
    from http.client import HTTPConnection
    from threading import Thread
    from urllib.parse import urlencode, urlsplit

    from scripts.devcontainer import fresh_native_custody_host_exchange as host

    identity, source = 'a'*64,'b'*40
    calls, pages, errors, workers = [],[],[],[]
    def preflight():
        return 'fixture','/var/run/docker.sock',identity,source
    monkeypatch.setattr(host.os,'getuid',lambda:1000)
    monkeypatch.setattr(host.os,'getgid',lambda:1000)
    monkeypatch.setattr(host.subprocess,'run',lambda *args,**kwargs: CompletedProcess(args,0,stdout=b''))
    monkeypatch.setattr(host.subprocess,'Popen',lambda *_a,**_k:pytest.fail('Legacy child must not launch'))
    monkeypatch.setattr(host,'start_selection',lambda *_a,**_k:pytest.fail('No selected owner signature while held'))
    def browser(url):
        def interact():
            try:
                target=urlsplit(url)
                conn=HTTPConnection(target.hostname,target.port,timeout=3)
                conn.request('GET',target.path)
                response=conn.getresponse()
                cookie=response.getheader('Set-Cookie').split(';')[0]
                response.read()
                conn.request('GET','/',headers={'Cookie':cookie})
                response=conn.getresponse()
                page=response.read().decode()
                csrf=re.search(r'name="csrf" value="([^"]+)"',page).group(1)
                conn.request('POST','/',urlencode({'csrf':csrf,'action':'prepare'}),
                    {'Origin':f'http://{target.netloc}','Cookie':cookie,'Content-Type':'application/x-www-form-urlencoded'})
                response=conn.getresponse()
                assert response.status==303
                response.read()
                conn.request('GET','/',headers={'Cookie':cookie})
                response=conn.getresponse()
                pages.append(response.read().decode())
            except Exception as exc:
                errors.append(exc)
        worker=Thread(target=interact,daemon=True)
        workers.append(worker)
        worker.start()
    monkeypatch.setattr(host,'_open_browser',browser)
    def docker(_context,args):
        calls.append(args[-1])
        assert args[-1]=='observe'
        return CompletedProcess(args,42)
    code=host.run_fresh_owner_installer(context='fixture',socket_source='/var/run/docker.sock',identity=identity,
        source=source,image='fixture',checkout=tmp_path,preflight=preflight,docker=docker,
        operator_args=lambda *args:['run',args[-1]])
    for worker in workers:
        worker.join(3)
    assert code==1 and calls==['observe','observe'] and not errors
    assert len(pages)==1 and 'Setup Needs Independent Enrollment' in pages[0]
    assert 'No infrastructure was initialized' in pages[0]
