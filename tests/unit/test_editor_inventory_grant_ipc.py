import socket
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.security.local_publication_ipc import send_frame
from scripts.devcontainer import inventory_editor_grant_ipc as ipc
from scripts.devcontainer.inventory_editor_grant import issue_editor_grant
from tests.unit.test_editor_inventory_publish_authority import INTENT, NOW


@pytest.mark.parametrize(
    'case', ['valid', 'lost_ack', 'editor_peer', 'writer_peer', 'wrong_server', 'drift', 'bad_grant', 'stale']
)
def test_reviewer_delivery_never_trusts_peer_scope_or_unsigned_grant(case, tmp_path, monkeypatch):
    if ipc.os.geteuid() != 0:
        pytest.skip('requires root for synthetic installer inbox')
    key = Ed25519PrivateKey.generate()
    pin = tmp_path / 'editor-publish-reviewer.pub'
    pin.write_bytes(key.public_key().public_bytes_raw().hex().encode())
    pin.chmod(0o444)
    raw = issue_editor_grant(
        current=lambda: (INTENT, 11),
        authenticated_reviewer=11,
        authenticated_at=NOW,
        confirm=lambda _: True,
        sign=key.sign,
        clock=lambda: NOW,
    )
    left, right = socket.socketpair()
    effective_reviewer = {
        'editor_peer': INTENT.dispatch.scope.web_uid,
        'writer_peer': INTENT.writer_uid,
    }.get(case, 1202)
    monkeypatch.setattr(ipc, 'peer_uid', lambda s: effective_reviewer if s is left else int(case == 'wrong_server'))
    if case == 'lost_ack':
        def drop_staging_ack(connection, frame):
            if connection is not left:
                send_frame(connection, frame)
                return
            assert frame == {'status': 'staged'}
            connection.shutdown(socket.SHUT_WR)
            raise BrokenPipeError('synthetic acknowledgement loss')

        monkeypatch.setattr(ipc, 'send_frame', drop_staging_ack)
    looked_up = []
    current = replace(INTENT, fingerprint='b' * 64) if case == 'drift' else INTENT

    def resolve(dispatch):
        looked_up.append(dispatch)
        return current, 12 if case == 'stale' else 11

    with left, right, ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(
            ipc.receive_grant, left, dispatch=INTENT.dispatch, reviewer_uid=1202,
            reviewer_id=11, directory=tmp_path, resolve=resolve, clock=lambda: NOW,
        )
        if case == 'bad_grant':
            send_frame(right, {'grant': 'bad'})
        elif case == 'valid':
            ipc.send_grant(right, raw)
        elif case == 'lost_ack':
            with pytest.raises(ValueError, match='Incomplete publication frame'):
                ipc.send_grant(right, raw)
        else:
            with pytest.raises(ValueError):
                ipc.send_grant(right, raw)
        if case == 'wrong_server':
            right.shutdown(socket.SHUT_RDWR)
        assert result.result(timeout=3) is (case in ('valid', 'lost_ack'))
    output = tmp_path / f'editor-publish-{INTENT.operation}.json'
    assert output.exists() is (case in ('valid', 'lost_ack'))
    if case in ('valid', 'lost_ack'):
        assert output.read_bytes() == raw
    if case == 'lost_ack':
        assert looked_up == [INTENT.dispatch]
        assert not list(tmp_path.glob('.grant-*'))
    if case in ('editor_peer', 'writer_peer', 'wrong_server', 'bad_grant'):
        assert looked_up == []


def test_listener_skips_untrusted_peer_then_stops_after_first_staged_grant(tmp_path, monkeypatch):
    if ipc.os.geteuid() != 0:
        pytest.skip('requires root for synthetic installer inbox')
    key = Ed25519PrivateKey.generate()
    pin = tmp_path / 'editor-publish-reviewer.pub'
    pin.write_bytes(key.public_key().public_bytes_raw().hex().encode())
    pin.chmod(0o444)
    raw = issue_editor_grant(
        current=lambda: (INTENT, 11), authenticated_reviewer=11,
        authenticated_at=NOW, confirm=lambda _: True, sign=key.sign, clock=lambda: NOW,
    )
    from threading import Event

    from app.security.local_publication_ipc import read_frame

    shutdown = Event()
    identities = iter((INTENT.dispatch.scope.web_uid, 0, 1202))
    monkeypatch.setattr(ipc, 'peer_uid', lambda _: next(identities))
    # A Linux abstract socket keeps the synthetic test out of the actual
    # installer paths. The deployment launcher supplies a protected pathname.
    address = '\0kaori-test-grant-' + key.public_key().public_bytes_raw().hex()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(address)
        listener.listen(1)
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(
                ipc.serve_grants, listener, dispatch=INTENT.dispatch, reviewer_uid=1202,
                reviewer_id=11, directory=tmp_path, resolve=lambda _: (INTENT, 11),
                clock=lambda: NOW, stop_requested=shutdown.is_set,
            )
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as intruder:
                    intruder.connect(address)
                    assert read_frame(intruder) == {'status': 'refused'}
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as reviewer:
                    reviewer.connect(address)
                    ipc.send_grant(reviewer, raw)
                assert result.result(timeout=3) is True
            finally:
                shutdown.set()
    assert (tmp_path / f'editor-publish-{INTENT.operation}.json').read_bytes() == raw


def test_installer_receiver_rejects_non_unix_listener(tmp_path):
    if ipc.os.geteuid() != 0:
        pytest.skip('requires root for synthetic installer inbox')
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        with pytest.raises(ValueError, match='not qualified'):
            ipc.serve_grants(
                listener, dispatch=INTENT.dispatch, reviewer_uid=1202, reviewer_id=11,
                directory=tmp_path, resolve=lambda _: (INTENT, 11), clock=lambda: NOW,
                stop_requested=lambda: True,
            )


@pytest.mark.parametrize('case', ['ready', 'unsafe_mode', 'wrong_group', 'existing'])
def test_installer_socket_uses_protected_path_and_never_clobbers(case, tmp_path):
    import os
    import stat

    if os.geteuid() != 0:
        pytest.skip('requires root for synthetic installer socket')
    gid = 1202
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    runtime.chmod(0o770 if case == 'unsafe_mode' else 0o710)
    os.chown(runtime, 0, 1201 if case == 'wrong_group' else gid)
    target = runtime / 'grant.sock'
    if case == 'existing':
        target.write_bytes(b'preserve')
    if case != 'ready':
        with pytest.raises((ValueError, OSError)):
            with ipc.installer_listener(runtime, reviewer_gid=gid):
                pytest.fail('Unqualified grant socket was started')
        if case == 'existing':
            assert target.read_bytes() == b'preserve'
        return

    with ipc.installer_listener(runtime, reviewer_gid=gid) as listener:
        info = target.lstat()
        assert stat.S_ISSOCK(info.st_mode) and (info.st_uid, info.st_gid) == (0, gid)
        assert stat.S_IMODE(info.st_mode) == 0o660
        listener.settimeout(2)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(target))
            connection, _ = listener.accept()
            with connection:
                assert ipc.peer_uid(connection) == 0
    assert not target.exists()


def test_protected_listener_delivers_from_distinct_real_uid(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from threading import Event

    if os.geteuid() != 0:
        pytest.skip('requires root for distinct synthetic installer/reviewer identities')
    uid = 1202
    key = Ed25519PrivateKey.generate()
    pin = tmp_path / 'editor-publish-reviewer.pub'
    pin.write_bytes(key.public_key().public_bytes_raw().hex().encode())
    pin.chmod(0o444)
    raw = issue_editor_grant(
        current=lambda: (INTENT, 11), authenticated_reviewer=11,
        authenticated_at=NOW, confirm=lambda _: True, sign=key.sign, clock=lambda: NOW,
    )
    stop = Event()
    with TemporaryDirectory(prefix='kaori-grant-synthetic-') as parent:
        outer = Path(parent)
        outer.chmod(0o711)
        directory = outer / 'installer'
        directory.mkdir()
        os.chown(directory, 0, uid)
        directory.chmod(0o710)
        with ipc.installer_listener(directory, reviewer_gid=uid) as listener, ThreadPoolExecutor(max_workers=1) as pool:
            receiving = pool.submit(
                ipc.serve_grants, listener, dispatch=INTENT.dispatch, reviewer_uid=uid, reviewer_id=11,
                directory=tmp_path, resolve=lambda _: (INTENT, 11), clock=lambda: NOW, stop_requested=stop.is_set,
            )
            try:
                script = (
                    'import base64,json,socket,struct,sys; '
                    'data=json.dumps({"grant":base64.b64encode(sys.stdin.buffer.read()).decode()},'
                    'separators=(",",":")).encode(); '
                    's=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); s.settimeout(3); '
                    's.connect(sys.argv[1]); s.sendall(struct.pack("!I",len(data))+data); '
                    'r=s.makefile("rb"); n=struct.unpack("!I",r.read(4))[0]; '
                    'assert json.loads(r.read(n)) == {"status":"staged"}'
                )
                subprocess.run(
                    [sys.executable, '-c', script, str(directory / 'grant.sock')],
                    input=raw, user=uid, group=uid, extra_groups=[], check=True, timeout=10,
                )
                assert receiving.result(timeout=3)
            finally:
                stop.set()
    assert (tmp_path / f'editor-publish-{INTENT.operation}.json').read_bytes() == raw
