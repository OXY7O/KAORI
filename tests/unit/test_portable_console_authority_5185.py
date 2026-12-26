"""Synthetic public console observations, never a host operation."""
import base64
import hashlib
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / 'scripts' / 'devcontainer'
sys.path.insert(0, str(SCRIPTS))
import portable_console_authority as console  # noqa: E402


def fixture():
    now = datetime.now(UTC)
    wire = b'fixture-public-only'
    digest = hashlib.sha256(wire).digest()
    key = base64.b64encode(wire).decode('ascii')
    fingerprint = 'SHA256:' + base64.b64encode(digest).decode('ascii').rstrip('=')
    row = {'host': 'fixture', 'binding_recorded_at': (now - timedelta(minutes=1)).isoformat(),
           'target': {'address': '192.0.2.1', 'ssh_port': 2222, 'host_key_digest': 'sha256:' + digest.hex()}}
    return row, key, fingerprint, now


def test_only_exact_retained_pin_qualifies(monkeypatch, tmp_path):
    row, key, fingerprint, _ = fixture()
    path = tmp_path / 'known_hosts'
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=f'[192.0.2.1]:2222 ssh-ed25519 {key}\n', stderr='')
    monkeypatch.setattr(console.subprocess, 'run', run)
    assert console.public_pin(row, path) == ('ssh-ed25519 ' + key, fingerprint)
    assert calls == [['ssh-keygen', '-F', '[192.0.2.1]:2222', '-f', str(path)]]
    row['target']['host_key_digest'] = 'sha256:' + '0' * 64
    with pytest.raises(RuntimeError):
        console.public_pin(row, path)


def test_console_observation_must_match_current_bound_fingerprint():
    row, key, fingerprint, now = fixture()
    payload = console.verify_observation(row, 'ssh-ed25519 ' + key, fingerprint, fingerprint, now=now)
    assert payload['target'] == row['target']
    assert payload['source_kind'] == 'independent_console'
    assert datetime.fromisoformat(payload['expires_at']) == now + timedelta(hours=1)
    with pytest.raises(RuntimeError):
        console.verify_observation(row, 'ssh-ed25519 ' + key, fingerprint, 'SHA256:' + 'x' * 43, now=now)
    with pytest.raises(RuntimeError):
        console.verify_observation(row, 'ssh-ed25519 ' + key, fingerprint, fingerprint, now=now - timedelta(hours=1))


def test_public_checkpoint_preserves_attested_packets_without_rewriting(tmp_path):
    row, key, fingerprint, now = fixture()
    tmp_path.chmod(0o700)
    payload = console.verify_observation(row, 'ssh-ed25519 ' + key, fingerprint, fingerprint, now=now)
    packet = {'target': row['target'], 'envelope': {'payload': payload, 'signature': 'a' * 128}}
    raw = console.evidence.canonical({'targets': [row]})
    identifier = console.save_checkpoint(tmp_path, raw, [packet])
    assert console.load_checkpoint(tmp_path, identifier, raw) == [packet]
    with pytest.raises(RuntimeError):
        console.load_checkpoint(tmp_path, identifier, console.evidence.canonical({'targets': [row | {'host': 'other'}]}))
    path = tmp_path / ('console-' + identifier + '.json')
    path.chmod(0o644)
    with pytest.raises(RuntimeError):
        console.load_checkpoint(tmp_path, identifier, raw)


def test_console_checker_postgresql_locks_only_user_row():
    from sqlalchemy.dialects import postgresql

    from scripts.ssh_console_workspace import console_checker_query

    statement = str(console_checker_query(1).compile(dialect=postgresql.dialect()))
    assert statement.rstrip().endswith('FOR UPDATE OF users')
