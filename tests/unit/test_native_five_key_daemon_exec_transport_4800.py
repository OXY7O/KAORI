"""Fixed one-way transport does not accept another PID, proof or request."""

from io import BytesIO
from pathlib import Path
from socket import socketpair

import pytest

from scripts.devcontainer import fresh_installer_native_input as native


def _request():
    return native.FiveKeyInputRequest(
        'kaori-dev-fresh-vscode-' + 'a' * 16, 'b' * 40,
        'c' * 32, 'd' * 32, 'custodian-share', 1, 1,
        'e' * 64, 'f' * 64, 'c' * 64,
    )


def test_fixed_courier_rejects_other_pid_before_writing_request(monkeypatch):
    from scripts.devcontainer import native_five_key_daemon_exec_transport as transport

    left, right = socketpair()
    try:
        monkeypatch.setattr(transport.native, '_peer', lambda _: native.Peer(23, 1000, 1000))
        monkeypatch.setattr(transport, '_socket_identity', lambda _: (1, 2))
        pipe = BytesIO()
        with pytest.raises(ValueError, match='private daemon'):
            transport.relay_input(left, BytesIO(), pipe, Path('/tmp/fixture/credential.sock'), (1, 2))
        assert pipe.getvalue() == b''
    finally:
        left.close()
        right.close()


def test_frame_rejects_oversized_and_truncated_data():
    from scripts.devcontainer import native_five_key_daemon_exec_transport as transport

    with pytest.raises(ValueError):
        transport.read_pipe_frame(BytesIO(b'\x00\x00\x04\x01'), 1024)
    with pytest.raises(ValueError):
        transport.read_pipe_frame(BytesIO(b'\x00\x00\x00\x02a'), 1024)
    data = transport.read_pipe_frame(BytesIO(b'\x00\x00\x00\x02ab'), 1024)
    assert type(data) is bytearray and data == b'ab'


def test_child_never_accepts_unsigned_owner_proof(monkeypatch, tmp_path):
    from scripts.devcontainer import native_five_key_daemon_exec_transport as transport

    left, right = socketpair()
    try:
        request = _request()
        monkeypatch.setattr(transport.native, '_peer', lambda _: native.Peer(2, 1000, 1000))
        native._send_frame(right, b'wrong-proof', 4096)
        with pytest.raises(ValueError, match='private daemon'):
            transport.receive_input(
                left, request, require_current=lambda: None,
                verify_server=lambda *_: 'not-the-request-hash',
            )
        # Only the public request was sent; no proof-ok or receipt was emitted.
        assert native._read_frame(right, native.MAX_REQUEST) == native._wire(request)
        right.setblocking(False)
        with pytest.raises(BlockingIOError):
            right.recv(1)
    finally:
        left.close()
        right.close()


@pytest.mark.parametrize('fault', ['none', 'request', 'proof-ack', 'receipt', 'current'])
def test_host_pipe_collects_only_after_qualified_request_and_proof_ack(fault):
    from scripts.devcontainer import native_five_key_daemon_exec_transport as transport

    request = _request()
    incoming = BytesIO()
    wire = native._wire(request)
    if fault == 'request':
        request_wire = wire.replace(b'custodian-share', b'recovery-password')
    else:
        request_wire = wire
    transport.write_pipe_frame(incoming, request_wire, native.MAX_REQUEST)
    transport.write_pipe_frame(incoming, b'wrong' if fault == 'proof-ack' else b'proof-ok', 64)
    transport.write_pipe_frame(incoming, b'wrong' if fault == 'receipt' else b'received', 64)
    incoming.seek(0)
    outgoing = BytesIO()
    calls = []
    content = bytearray(b'fixture-private-value')

    def current():
        if fault == 'current':
            raise ValueError()

    def collect(offered):
        assert offered == request
        calls.append('collect')
        return content

    def qualify(peer, offered):
        assert peer == 'verified-courier' and offered == request

    def call():
        transport.exchange_input(
            incoming, outgoing, request, peer='verified-courier', current=current,
            qualify=qualify, collect=collect, authenticate=lambda _: b'owner-proof',
        )

    if fault == 'none':
        call()
        assert calls == ['collect'] and content == bytearray(len(content))
    else:
        with pytest.raises(ValueError, match='private daemon'):
            call()
        assert calls == (['collect'] if fault == 'receipt' else [])
        if calls:
            assert content == bytearray(len(content))
    if fault in ('request', 'proof-ack', 'current'):
        assert b'fixture-private-value' not in outgoing.getvalue()


def test_transport_mode_is_explicit_and_rejects_invalid_wsl_identity():
    from scripts.devcontainer import native_five_key_daemon_exec_transport as transport

    assert transport.transport_mode('') == 'unix-peer'
    assert transport.transport_mode('Ubuntu') == 'daemon-exec'
    for value in (None, 'bad/name', 'Ubuntu\n', 'x y'):
        with pytest.raises(ValueError):
            transport.transport_mode(value)
