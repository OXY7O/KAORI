"""Test-only fixture relay keeps nested actual controller guards bounded."""

import io
import time
from types import SimpleNamespace

import pytest


def test_nested_role_proof_relay_requires_fresh_controller_guard(monkeypatch):
    from tests.integrations import native_persisted_authority_host_5562 as host

    packets = iter(
        (
            b'FIXTURE_SUPERVISOR_GUARD\n',
            b'REAL_OWNER_FRESH_PROFILE test\n',
            b'FIXTURE_SUPERVISOR_GUARD\n',
            b'FIXTURE_AUTHORITY_PROOF={"wire":"fixture"}\n',
        )
    )
    monkeypatch.setattr(host, 'line', lambda _parent, _cutoff: next(packets))
    parent = SimpleNamespace(stdin=io.BytesIO())
    checks = []
    cutoff = time.monotonic() + 5
    assert host.read_parent_proof(parent, cutoff, guard=lambda end: checks.append(end)) == {'wire': 'fixture'}
    assert checks == [cutoff, cutoff]
    assert parent.stdin.getvalue() == b'FIXTURE_SUPERVISOR_CURRENT\n' * 2


def test_nested_role_proof_refuses_missing_or_failed_controller_guard(monkeypatch):
    from tests.integrations import native_persisted_authority_host_5562 as host

    monkeypatch.setattr(host, 'line', lambda *_: b'FIXTURE_SUPERVISOR_GUARD\n')
    parent = SimpleNamespace(stdin=io.BytesIO())

    def deny(_end):
        raise ValueError('fixture guard refused')

    for guard in (None, deny):
        with pytest.raises(ValueError):
            host.read_parent_proof(parent, time.monotonic() + 5, guard=guard)
    assert parent.stdin.getvalue() == b''


def test_inventory_parser_reply_is_exact_one_line():
    import json

    import pytest

    from tests.integrations.worker_authority_custody_native_6460 import fixture_inventory_parser_reply

    wire = fixture_inventory_parser_reply('a' * 64)
    assert wire.endswith(bytes([10])) and wire.count(bytes([10])) == 1
    assert json.loads(wire) == {'fingerprint': 'a' * 64}
    with pytest.raises(ValueError):
        fixture_inventory_parser_reply('not-a-fingerprint')
