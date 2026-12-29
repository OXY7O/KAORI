"""Isolated publication of synthetic v4 public authority, no live writer."""

import os
import stat
from dataclasses import replace
from datetime import timedelta

import pytest
from test_remote_combined_technical_native_authority_4800 import prepared_with_reviewer as prepared_with_reviewer
from test_remote_technical_signed_handoff_4800 import _NOW

from scripts.devcontainer import worker_combined_technical_writer as writer
from scripts.devcontainer.worker_combined_technical_authority import combined_authority_files


@pytest.mark.skipif(
    os.geteuid() != 0, reason='Protected public filesystem fixture requires an isolated root test container'
)
@pytest.mark.parametrize('fault', [None, 'wrong-nonce', 'wrong-signature', 'lost-before', 'lost-after', 'no-mount'])
def test_writer_exclusive_atomic_current_publication(prepared_with_reviewer, tmp_path, monkeypatch, fault):
    value, p, pins, roots, reviewer = prepared_with_reviewer
    now = _NOW + timedelta(seconds=2)
    nonce = '9' * 64
    monkeypatch.setattr(writer, '_DEST', tmp_path)
    monkeypatch.setattr(writer, '_writer_mount', lambda project: fault != 'no-mount' and project == p.project)
    proof = writer.authorize_combined_publication(
        p, pins, roots, value, reviewer, nonce=nonce, now=now, read_current=lambda: value
    )
    assert proof is not None
    calls = 0

    def current():
        nonlocal calls
        calls += 1
        if fault == 'lost-before' and calls >= 2 or fault == 'lost-after' and calls >= 3:
            return None
        return value

    original_nonce = nonce
    if fault == 'wrong-nonce':
        nonce = '8' * 64
    if fault == 'wrong-signature':
        proof = replace(proof, signature=b'0' * 64)
    outcome = writer.publish_combined_authority(
        p, pins, roots, value, proof, nonce=nonce, clock=lambda: now, read_current=current
    )
    folder = tmp_path / value.reservation.nonce
    if fault in ('wrong-nonce', 'wrong-signature', 'no-mount'):
        assert outcome.status == 'refused'
        assert list(tmp_path.iterdir()) == []
        return
    if fault == 'lost-before':
        assert outcome.status == 'reconciliation_required'
        assert (folder / '.staged').exists()
        assert not (folder / 'authority').exists()
    else:
        assert outcome.status == ('published_unverified' if fault == 'lost-after' else 'published')
        assert not (folder / '.staged').exists()
        filenames = ('authority.json', 'measurement.json', 'intent.json')
        assert list(sorted(x.name for x in (folder / 'authority').iterdir())) == sorted(filenames)
        for name, raw in zip(filenames, combined_authority_files(value), strict=True):
            path = folder / 'authority' / name
            assert path.read_bytes() == raw
            assert stat.S_IMODE(path.stat().st_mode) == 0o644
    retry = writer.publish_combined_authority(
        p, pins, roots, value, proof, nonce=original_nonce, clock=lambda: now, read_current=lambda: value
    )
    assert retry.status == 'reconciliation_required'


def test_actual_writer_mount_requires_root_and_fixed_mount():
    assert not writer._writer_mount('kaori-dev-fresh-vscode-' + 'a' * 16)
