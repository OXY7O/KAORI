"""Authenticated exact publication transport through actual disposable DB owner.

Synthetic public authority and isolated root filesystem only; no installed
writer, credential, host access or execution.
"""

import json
import socket
import threading
from datetime import UTC, datetime

import pytest
from test_remote_combined_technical_controller_4800 import controller as controller
from test_remote_combined_technical_decisions_4800 import native as native
from test_remote_combined_technical_owner_session_4800 import pair as pair
from test_remote_combined_technical_owner_transport_4800 import candidate as candidate

from app.bootstrap.combined_technical_owner_operator import admission_request_wire
from scripts.devcontainer import worker_combined_technical_owner_transport as owner_transport
from scripts.devcontainer import worker_combined_technical_writer as writer
from scripts.devcontainer import worker_combined_technical_writer_transport as transport
from scripts.devcontainer.worker_combined_technical_authority import (
    MountedCombinedAuthority,
    decode_mounted_combined_authority,
)


def clock():
    return datetime.now(UTC)


@pytest.mark.parametrize('fault', [None, 'reused-owner', 'lost-readback'])
def test_exact_authority_publication_via_bound_current_owner_and_independent_readback(
    pair, tmp_path, monkeypatch, fault
):
    candidate, reservation, reviewer, owner, bound, read_pins, exchange, calls = pair
    _, p, pins, roots, req, authority, intent, _ = candidate
    staged = owner_transport.invoke_combined_admission_owner(
        bound,
        admission_request_wire('consume', intent.binding, req.target.targets, authority),
        read_pins=read_pins,
        clock=clock,
        exchange=exchange,
    )
    assert staged.status == 'committed'
    value = MountedCombinedAuthority(authority, intent.binding, req.target.targets, staged.value, reservation)
    monkeypatch.setattr(writer, '_DEST', tmp_path)
    monkeypatch.setattr(writer, '_writer_mount', lambda project: project == p.project)
    left, right = socket.socketpair()
    left.settimeout(6)
    right.settimeout(6)
    hr, hw = left.makefile('rb'), left.makefile('wb')
    rr, rw = right.makefile('rb'), right.makefile('wb')
    failures = []

    def run():
        try:
            transport.serve_writer(p, pins, roots, reservation, rr, rw, binding_current=lambda: True, clock=clock)
        except Exception as exc:
            failures.append(type(exc).__name__)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    last = None
    count = 0

    def read_owner():
        nonlocal last, count
        count += 1
        if fault == 'reused-owner' and count == 2:
            return last
        last = transport.collect_publication_owner_reply(
            bound, value, read_pins=read_pins, clock=clock, exchange=exchange
        )
        return last

    def review(raw):
        return exchange('combined-publication-review', raw, 20, json.loads(raw)['nonce'])

    def readback():
        if fault == 'lost-readback':
            return None
        folder = tmp_path / reservation.nonce / 'authority'
        files = tuple((folder / name).read_bytes() for name in ('authority.json', 'measurement.json', 'intent.json'))
        return decode_mounted_combined_authority(
            *files, p=p, runtime_pins=pins, roots=roots, reservation=reservation, now=clock()
        )

    try:
        assert transport._line(hr) == transport.ready(reservation)
        result = transport.run_prepared_publication(
            p,
            pins,
            roots,
            value,
            reviewer_exchange=review,
            writer_reader=hr,
            writer_writer=hw,
            read_owner=read_owner,
            readback=readback,
            binding_current=lambda: True,
            clock=clock,
        )
        if fault is None:
            assert result.status == 'published' and count == 4 and reviewer.publication.closed
            assert (tmp_path / reservation.nonce / 'authority').is_dir()
            assert not failures
        else:
            assert result.status == 'reconciliation_required'
            if fault == 'reused-owner':
                assert not (tmp_path / reservation.nonce / 'authority').exists()
            else:
                assert (tmp_path / reservation.nonce / 'authority').is_dir()
    finally:
        for sock in (left, right):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        thread.join(timeout=2)
        assert not thread.is_alive()
        for stream in (hr, hw, rr, rw):
            try:
                stream.close()
            except BrokenPipeError:
                if fault is None:
                    raise
        left.close()
        right.close()
