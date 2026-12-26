import socket
from concurrent.futures import ThreadPoolExecutor

import pytest

from scripts.devcontainer.inventory_editor_browser_bridge import qualify_reviewer_endpoint
from scripts.devcontainer.inventory_editor_browser_pipe import copy_tls

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
IMAGE = 'sha256:' + 'b' * 64


@pytest.mark.parametrize('case', ['valid', 'editor', 'writes', 'wrong_image', 'publish_port', 'root'])
def test_bridge_targets_only_exact_independent_immutable_reviewer(case):
    record = {
        'Id': 'c' * 64, 'Image': IMAGE, 'State': {'Running': True},
        'HostConfig': {'ReadonlyRootfs': True, 'Privileged': False, 'PortBindings': {}},
        'Config': {
            'Labels': {'com.docker.compose.project': PROJECT, 'com.docker.compose.service': 'editor-inventory-reviewer'},
            'User': '1202:1202',
            'Entrypoint': ['python', '-B', '-m', 'scripts.devcontainer.inventory_editor_launch', 'reviewer'],
        },
        'Mounts': [{'Type': 'volume', 'RW': False}],
    }
    if case == 'editor':
        record['Config']['Labels']['com.docker.compose.service'] = 'workspace'
    elif case == 'writes':
        record['Mounts'][0]['RW'] = True
    elif case == 'wrong_image':
        record['Image'] = 'sha256:' + 'd' * 64
    elif case == 'publish_port':
        record['HostConfig']['PortBindings'] = {'5444/tcp': [{}]}
    elif case == 'root':
        record['Config']['User'] = '0:0'
    if case == 'valid':
        assert qualify_reviewer_endpoint([record], project=PROJECT, image=IMAGE) == 'c' * 64
    else:
        with pytest.raises(ValueError):
            qualify_reviewer_endpoint([record], project=PROJECT, image=IMAGE)


def test_tls_pipe_roundtrip_and_half_close_without_interpreting_bytes():
    a, ingress = socket.socketpair()
    egress, b = socket.socketpair()
    with a, ingress, egress, b, ThreadPoolExecutor(max_workers=1) as pool:
        a.settimeout(2)
        b.settimeout(2)
        result = pool.submit(copy_tls, ingress.fileno(), ingress.fileno(), egress, lifetime=2)
        a.sendall(b'\x16\x03\x01\x00\x00')
        assert b.recv(5) == b'\x16\x03\x01\x00\x00'
        a.shutdown(socket.SHUT_WR)
        assert b.recv(5) == b''
        b.sendall(b'\x17\x03\x03\x00\x00')
        b.shutdown(socket.SHUT_WR)
        assert a.recv(5) == b'\x17\x03\x03\x00\x00'
        result.result(timeout=3)


def test_browser_and_reviewer_copies_across_stdio_preserve_request_half_close():
    import os

    browser, host = socket.socketpair()
    service, backend = socket.socketpair()
    req_reader, req_writer = os.pipe()
    reply_reader, reply_writer = os.pipe()
    with (
        browser, host, service, backend,
        os.fdopen(req_reader, 'rb', buffering=0) as receiver_input,
        os.fdopen(req_writer, 'wb', buffering=0) as bridge_output,
        os.fdopen(reply_reader, 'rb', buffering=0) as bridge_input,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        def service_copy():
            with os.fdopen(reply_writer, 'wb', buffering=0) as receiver_output:
                copy_tls(receiver_input.fileno(), receiver_output.fileno(), service, lifetime=3)

        service_task = pool.submit(service_copy)
        bridge_task = pool.submit(copy_tls, bridge_input.fileno(), bridge_output.fileno(), host,
                                  lifetime=3, close_local_input=bridge_output.close)
        browser.settimeout(2)
        backend.settimeout(2)
        browser.sendall(b'review')
        browser.shutdown(socket.SHUT_WR)
        assert backend.recv(32) == b'review'
        assert backend.recv(32) == b''
        backend.sendall(b'acknowledged')
        backend.shutdown(socket.SHUT_WR)
        assert browser.recv(32) == b'acknowledged'
        bridge_task.result(timeout=3)
        service_task.result(timeout=3)



def test_pending_authentication_bridge_qualifies_only_exact_runtime():
    from scripts.devcontainer.inventory_editor_browser_bridge import _AUTH_MOUNTS, qualify_reviewer_endpoint

    project = 'kaori-dev-fresh-vscode-' + '1' * 16
    image, container = 'sha256:' + '2' * 64, '3' * 64
    runtime = {
        'NetworkMode': f'{project}_default', 'PublishAllPorts': False, 'CapDrop': ['ALL'],
        'SecurityOpt': ['no-new-privileges:true'], 'Privileged': False, 'ReadonlyRootfs': True,
    }
    record = {
        'Id': container, 'Image': image, 'State': {'Running': True}, 'HostConfig': runtime,
        'Config': {
            'User': '1203:1203',
            'Entrypoint': ['python', '-B', '-m', 'scripts.devcontainer.inventory_editor_launch',
                           'pending-authentication'],
            'Labels': {'com.docker.compose.project': project,
                       'com.docker.compose.service': 'editor-inventory-pending-authentication'},
        },
        'Mounts': [{'Type': 'volume', 'RW': False, 'Destination': path} for path in _AUTH_MOUNTS],
    }
    assert qualify_reviewer_endpoint([record], project=project, image=image, pending_authentication=True) == container
    for change in ({'NetworkMode': 'host'}, {'PublishAllPorts': True}, {'CapAdd': ['CHOWN']}, {'SecurityOpt': []}):
        with pytest.raises(ValueError):
            qualify_reviewer_endpoint(
                [{**record, 'HostConfig': {**runtime, **change}}],
                project=project, image=image, pending_authentication=True,
            )
    with pytest.raises(ValueError):
        qualify_reviewer_endpoint(
            [{**record, 'Mounts': [*record['Mounts'], {'Type': 'volume', 'RW': False, 'Destination': '/unexpected'}]}],
            project=project, image=image, pending_authentication=True,
        )
    with pytest.raises(ValueError):
        qualify_reviewer_endpoint([record], project=project, image=image)


def test_active_browser_copy_cannot_outlive_exclusive_editor_guard():
    from threading import Event

    a, ingress = socket.socketpair()
    egress, b = socket.socketpair()
    invalid = Event()

    def guard():
        if invalid.is_set():
            raise ValueError('Exclusive editor resumed.')

    with a, ingress, egress, b, ThreadPoolExecutor(max_workers=1) as pool:
        a.settimeout(2)
        b.settimeout(2)
        result = pool.submit(copy_tls, ingress.fileno(), ingress.fileno(), egress, lifetime=3, guard=guard)
        a.sendall(b'first')
        assert b.recv(5) == b'first'
        invalid.set()
        a.sendall(b'forbidden')
        with pytest.raises(ValueError, match='Exclusive editor resumed'):
            result.result(timeout=2)
        b.settimeout(0.2)
        with pytest.raises(TimeoutError):
            b.recv(9)


def test_exclusive_authentication_endpoint_cannot_use_unguarded_legacy_bridge():
    from scripts.devcontainer.inventory_editor_browser_bridge import _AUTH_MOUNTS

    cid = 'c' * 64
    record = {
        'Id': cid, 'Image': IMAGE, 'State': {'Running': True},
        'HostConfig': {
            'NetworkMode': f'{PROJECT}_default', 'PublishAllPorts': False, 'CapDrop': ['ALL'],
            'SecurityOpt': ['no-new-privileges:true'], 'Privileged': False, 'ReadonlyRootfs': True,
        },
        'Config': {
            'User': '1203:1203',
            'Entrypoint': ['python', '-B', '-m', 'scripts.devcontainer.inventory_editor_launch',
                           'pending-authentication-exclusive'],
            'Labels': {'com.docker.compose.project': PROJECT,
                       'com.docker.compose.service': 'editor-inventory-pending-authentication'},
        },
        'Mounts': [{'Type': 'volume', 'RW': False, 'Destination': path} for path in _AUTH_MOUNTS],
    }
    with pytest.raises(ValueError):
        qualify_reviewer_endpoint([record], project=PROJECT, image=IMAGE, pending_authentication=True)
    assert qualify_reviewer_endpoint(
        [record], project=PROJECT, image=IMAGE, pending_authentication=True, exclusive=True,
    ) == cid
    with pytest.raises(ValueError):
        qualify_reviewer_endpoint([record], project=PROJECT, image=IMAGE, exclusive=True)


def test_canonical_port_conflict_stops_before_private_operator(monkeypatch):
    from scripts.devcontainer import inventory_editor_browser_bridge as bridge

    with socket.socket() as occupied:
        occupied.bind(('127.0.0.1', 0))
        occupied.listen()
        monkeypatch.setattr(bridge, 'CANONICAL_BROWSER_PORT', occupied.getsockname()[1])
        monkeypatch.setattr(bridge.subprocess, 'check_output', lambda *args, **kwargs: '')

        def unexpected(*args, **kwargs):
            pytest.fail('Private operator must not start while canonical address is occupied.')

        monkeypatch.setattr(bridge.subprocess, 'Popen', unexpected)
        with pytest.raises(OSError):
            bridge.run_private_exclusive_checker(
                context='default', project=PROJECT, image=IMAGE, operator_command=['unused'],
            )


def test_canonical_listener_has_exclusive_ownership_and_releases(monkeypatch):
    from scripts.devcontainer import inventory_editor_browser_bridge as bridge

    with socket.socket() as initial:
        initial.bind(('127.0.0.1', 0))
        port = initial.getsockname()[1]
    monkeypatch.setattr(bridge, 'CANONICAL_BROWSER_PORT', port)
    monkeypatch.setattr(bridge.platform, 'release', lambda: 'native-linux')
    with bridge.reserve_canonical_browser_listener() as reserved:
        assert reserved.getsockname() == ('127.0.0.1', port)
        with socket.socket() as second, pytest.raises(OSError):
            second.bind(('127.0.0.1', port))
    with socket.socket() as restored:
        restored.bind(('127.0.0.1', port))


def test_exclusive_bridge_refuses_unreserved_listener():
    from scripts.devcontainer import inventory_editor_browser_bridge as bridge

    with pytest.raises(ValueError, match='reserved canonical listener'):
        bridge.bridge_reviewer(
            context='default', container_id='c' * 64, project=PROJECT, image=IMAGE,
            pending_authentication=True, exclusive=True, stop_requested=lambda: False,
        )


@pytest.mark.parametrize('checker_failure', [False, True])
def test_lifecycle_ingress_drains_then_restores_same_normal_owner(tmp_path, monkeypatch, checker_failure):
    from contextlib import nullcontext
    from threading import Event, Thread
    from time import monotonic, sleep

    from scripts.devcontainer import inventory_editor_browser_bridge as bridge
    from scripts.devcontainer import inventory_editor_ingress_owner as owner

    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(bridge, 'CANONICAL_BROWSER_PORT', port)
    monkeypatch.setattr(bridge.platform, 'release', lambda: 'native-test')
    monkeypatch.setattr(owner, '_workspace', lambda *args: 'c' * 64)
    finished, connected, drained = Event(), Event(), Event()
    monkeypatch.setattr(owner, '_source_digest', lambda: 'new' if finished.is_set() else 'original')

    def normal_connection(context, workspace, browser, stop):
        with browser:
            assert workspace == 'c' * 64
            connected.set()
            assert stop.wait(5)
            drained.set()

    monkeypatch.setattr(owner, '_normal_connection', normal_connection)

    errors = []

    def serve():
        try:
            owner.serve_editor_ingress('default', PROJECT, 'c' * 64, tmp_path)
        except Exception as exc:
            errors.append(exc)

    relay = Thread(target=serve, daemon=True)
    relay.start()
    try:
        deadline = monotonic() + 5
        while owner._read_ready(tmp_path) is None and monotonic() < deadline:
            sleep(0.05)
        first = owner._read_ready(tmp_path)
        assert first is not None
        with socket.create_connection(('127.0.0.1', port), timeout=2):
            assert connected.wait(2)
            outcome = pytest.raises(RuntimeError, match='synthetic checker failure') if checker_failure else nullcontext()
            with outcome, owner.exclusive_ingress_lease(tmp_path):
                assert drained.is_set()
                assert owner._read_ready(tmp_path) is None
                with bridge.reserve_canonical_browser_listener() as protected:
                    assert protected.getsockname() == ('127.0.0.1', port)
                if checker_failure:
                    raise RuntimeError('synthetic checker failure')
        assert owner._read_ready(tmp_path) == first
    finally:
        finished.set()
        relay.join(6)
    assert not relay.is_alive()
    assert not errors


def test_lifecycle_ingress_requires_existing_normal_owner(tmp_path):
    from scripts.devcontainer.inventory_editor_ingress_owner import exclusive_ingress_lease

    with pytest.raises(ValueError, match='not ready'):
        with exclusive_ingress_lease(tmp_path):
            pytest.fail('No protected checker without owned normal ingress.')


def test_normal_ingress_moves_opaque_asset_larger_than_protected_limit(monkeypatch):
    import subprocess
    import sys
    from pathlib import Path
    from threading import Event, Thread

    from scripts.devcontainer import inventory_editor_ingress_owner as owner

    original_popen = subprocess.Popen

    def normal_pipe(argv, **kwargs):
        assert argv[-1] == 'editor'
        assert '1000:1000' in argv
        assert 'c' * 64 in argv
        assert argv[-3] == '-c'
        assert argv[-2] == Path(owner.__file__).with_name('inventory_editor_browser_pipe.py').read_text(encoding='utf-8')
        return original_popen(
            [sys.executable, '-c', 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())'],
            **kwargs,
        )

    monkeypatch.setattr(owner.subprocess, 'Popen', normal_pipe)
    data = b'\x16\x03\x03' + b'x' * 500_000
    browser, host = socket.socketpair()
    with browser, host:
        stop = Event()
        worker = Thread(target=owner._normal_connection, args=('default', 'c' * 64, host, stop), daemon=True)
        worker.start()
        try:
            browser.settimeout(5)
            browser.sendall(data)
            browser.shutdown(socket.SHUT_WR)
            received = bytearray()
            while part := browser.recv(65536):
                received.extend(part)
            assert received == data
        finally:
            stop.set()
            worker.join(5)
        assert not worker.is_alive()


def test_browser_bridge_serves_second_connection_while_first_is_idle(monkeypatch):
    """A real browser opens parallel TCP streams; an idle one must not block the next."""
    import subprocess
    import sys
    from threading import Event, Thread
    from time import monotonic, sleep

    from scripts.devcontainer import inventory_editor_browser_bridge as bridge

    original_popen = subprocess.Popen
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(bridge, 'REVIEW_PORT', port)
    monkeypatch.setattr(bridge.subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout='[]'))
    monkeypatch.setattr(bridge, 'qualify_reviewer_endpoint', lambda *a, **kw: 'c' * 64)

    def opaque_pipe(argv, **kwargs):
        assert argv[-1] == 'scripts.devcontainer.inventory_editor_browser_pipe'
        assert '1202:1202' in argv
        return original_popen(
            [sys.executable, '-u', '-c', 'import os; b=os.read(0, 5); os.write(1, b)'],
            **kwargs,
        )

    monkeypatch.setattr(bridge.subprocess, 'Popen', opaque_pipe)
    stop = Event()
    errors = []

    def serve():
        try:
            bridge.bridge_reviewer(
                context=None, container_id='c' * 64, project=PROJECT, image=IMAGE,
                stop_requested=stop.is_set,
            )
        except Exception as exc:
            errors.append(exc)

    server = Thread(target=serve, daemon=True)
    server.start()
    try:
        deadline = monotonic() + 3
        while True:
            try:
                first = socket.create_connection(('127.0.0.1', port), timeout=0.5)
                break
            except ConnectionRefusedError:
                if monotonic() >= deadline:
                    raise
                sleep(0.02)
        with first, socket.create_connection(('127.0.0.1', port), timeout=2) as second:
            second.settimeout(2)
            second.sendall(b'hello')
            assert second.recv(5) == b'hello'
    finally:
        stop.set()
        server.join(5)
    assert not server.is_alive()
    assert not errors


def test_exclusive_guard_failure_closes_all_parallel_browser_streams(monkeypatch):
    import json
    import subprocess
    import sys
    from threading import Event, Thread

    from scripts.devcontainer import inventory_editor_browser_bridge as bridge
    from scripts.devcontainer import inventory_editor_overlap_observation as observation

    cid = 'c' * 64
    original_popen = subprocess.Popen
    invalid, stop = Event(), Event()
    monkeypatch.setattr(bridge.platform, 'release', lambda: 'native-test')
    monkeypatch.setattr(bridge.subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout='[]'))
    monkeypatch.setattr(bridge, 'qualify_reviewer_endpoint', lambda *a, **kw: cid)

    def inspect_command(argv, **kwargs):
        if 'ps' in argv:
            return cid
        if 'inspect' in argv:
            return json.dumps([{'Id': cid}]).encode()
        if 'read_pending_decision' in argv[-1]:
            return '2 1974'
        return b'{}'

    def confirm_guard(**kwargs):
        if invalid.is_set():
            raise ValueError('Editor resumed.')

    def opaque_pipe(argv, **kwargs):
        assert argv[-1] == 'pending-authentication'
        assert '1203:1203' in argv
        return original_popen(
            [sys.executable, '-u', '-c', 'import os\nwhile b := os.read(0, 5): os.write(1, b)'],
            **kwargs,
        )

    monkeypatch.setattr(bridge.subprocess, 'check_output', inspect_command)
    monkeypatch.setattr(bridge.subprocess, 'Popen', opaque_pipe)
    monkeypatch.setattr(observation, 'qualify_exclusive_editor_guard', confirm_guard)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(bridge, 'CANONICAL_BROWSER_PORT', port)
    errors = []
    with bridge.reserve_canonical_browser_listener() as listener:
        def serve():
            try:
                bridge.bridge_reviewer(
                    context=None, container_id=cid, project=PROJECT, image=IMAGE,
                    pending_authentication=True, exclusive=True, stop_requested=stop.is_set,
                    canonical_listener=listener,
                )
            except Exception as exc:
                errors.append(exc)

        server = Thread(target=serve, daemon=True)
        server.start()
        try:
            with (
                socket.create_connection(('127.0.0.1', port), timeout=2) as first,
                socket.create_connection(('127.0.0.1', port), timeout=2) as second,
            ):
                for connection in (first, second):
                    connection.sendall(b'hello')
                    assert connection.recv(5) == b'hello'
                invalid.set()
                server.join(3)
                assert not server.is_alive()
                assert len(errors) == 1 and isinstance(errors[0], RuntimeError)
                for connection in (first, second):
                    try:
                        connection.sendall(b'never')
                        assert connection.recv(5) == b''
                    except (BrokenPipeError, ConnectionResetError):
                        pass
        finally:
            stop.set()
            server.join(5)


def test_ingress_lease_accepts_only_a_committed_workspace_retirement(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from scripts.devcontainer import inventory_editor_ingress_owner as owner

    record = {'workspace': 'a' * 64}
    retired = False
    ready = record
    locked = True

    @contextmanager
    def lock(path):
        nonlocal ready, locked
        if path.name == 'review.lock':
            ready = None
            try:
                yield True
            finally:
                locked = not retired
                ready = None if retired else record
        else:
            yield True

    monkeypatch.setattr(owner, '_read_ready', lambda _: ready)
    monkeypatch.setattr(owner, '_busy', lambda _: locked)
    monkeypatch.setattr(owner, '_lock', lock)
    with owner.exclusive_ingress_lease(tmp_path, workspace_switch_committed=lambda: retired):
        retired = True
    assert ready is None and not locked


@pytest.mark.parametrize('case', ['committed', 'refused', 'foreign', 'wrong_successor', 'busy'])
def test_signed_successor_switch_holds_retired_ingress_locks(case, tmp_path, monkeypatch):
    from scripts.devcontainer import inventory_editor_ingress_owner as owner

    initial = ('a'*64, 'sha256:'+'1'*64)
    successor = ('b'*64, IMAGE)
    current = [initial]
    committed = [False]
    monkeypatch.setattr(owner, '_read_ready', lambda _: None)
    monkeypatch.setattr(owner, '_busy', lambda _: False)
    def direct(context, project):
        assert (context, project) == ('fixture', PROJECT)
        if case == 'foreign':
            raise ValueError('foreign owner')
        return current[0]
    monkeypatch.setattr(owner, '_direct_publisher_workspace', direct, raising=False)
    if case == 'busy':
        from contextlib import contextmanager

        @contextmanager
        def lock(_):
            yield False
        monkeypatch.setattr(owner, '_lock', lock)
    entered = []
    def switch():
        with owner.publisher_switch_ingress_lease(tmp_path, context='fixture', project=PROJECT,
                candidate=IMAGE, workspace_switch_committed=lambda: committed[0]):
            entered.append(True)
            if case in ('committed', 'wrong_successor'):
                committed[0] = True
                current[0] = successor if case == 'committed' else ('c'*64, 'sha256:'+'3'*64)
    if case in ('committed', 'refused'):
        switch()
        assert entered == [True]
    else:
        with pytest.raises(ValueError):
            switch()
        assert entered == ([True] if case == 'wrong_successor' else [])


@pytest.mark.parametrize('case', ['exact', 'foreign', 'mutable', 'wrong_port', 'paused'])
def test_direct_publisher_ingress_requires_unique_immutable_loopback_owner(case, monkeypatch):
    import json
    from copy import deepcopy

    from scripts.devcontainer import inventory_editor_ingress_owner as owner

    row = {'Id': 'a'*64, 'Image': IMAGE, 'State': {'Running': True, 'Paused': False},
           'Config': {'User': '1000:1000'}, 'HostConfig': {'ReadonlyRootfs': True, 'Privileged': False,
               'PortBindings': {'5000/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '5443'}]}}}
    rows = [row]
    if case == 'foreign':
        rows.append(dict(deepcopy(row), Id='b'*64))
    elif case == 'mutable':
        row['HostConfig']['ReadonlyRootfs'] = False
    elif case == 'wrong_port':
        row['HostConfig']['PortBindings']['5000/tcp'][0]['HostIp'] = '0.0.0.0'
    elif case == 'paused':
        row['State']['Paused'] = True
    monkeypatch.setattr(owner, '_workspace', lambda *_: 'a'*64)
    monkeypatch.setattr(owner, '_docker', lambda _ctx, operation, *_args: (
        '\n'.join(r['Id'] for r in rows) if operation == 'ps' else json.dumps(rows)))
    if case == 'exact':
        assert owner._direct_publisher_workspace('fixture', PROJECT) == ('a'*64, IMAGE)
    else:
        with pytest.raises(ValueError):
            owner._direct_publisher_workspace('fixture', PROJECT)
