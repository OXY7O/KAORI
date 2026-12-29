"""Native source receipt publication, exact owner proof, disposable directory only."""

import os
from datetime import timedelta
from hashlib import sha256

import pytest
from test_combined_native_witness_producer_4800 import appointment, provider_wires
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS

from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_provider_publication as publication
from scripts.devcontainer import combined_native_witness_installer as installer

PURPOSE = 'dns_resolution'


def prepare(f, wire):
    return publication.prepare_native_provider_publication(
        installation=f['installation'],
        appointment=appointment(f),
        purpose=PURPOSE,
        context=f['context'],
        binding=f['binding'],
        targets=_TARGETS,
        result_wire=f['result'],
        root_key=f['root'].public_key(),
        receipt_wire=f['receipt'],
        provider_wire=wire,
        not_before=_NOW,
        not_after=_END,
        clock=lambda: _NOW + timedelta(seconds=3),
        read_current=lambda: f['installation'],
        excluded_keys=f['excluded'],
    )


def test_single_purpose_writer_actual_create_only_readback(prepared, tmp_path, monkeypatch):
    f = prepared
    wire = provider_wires(f)[PURPOSE]
    p = prepare(f, wire)
    mounts = installer.native_witness_mounts(f['scope'].project, 'provider-writer:' + PURPOSE)
    assert len(mounts) == 1 and 'readonly' not in mounts[0] and '/providers/' + PURPOSE in mounts[0]
    assert 'provider-writer' in mounts[0]
    monkeypatch.setattr(
        publication, '_open_provider_writer', lambda project, purpose: os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    )
    assert (
        publication.publish_native_provider_receipt(f['scope'].project, PURPOSE, p, read_current=lambda: p)
        == 'published'
    )
    original = {v.name: v.read_bytes() for v in tmp_path.iterdir()}
    assert (
        publication.publish_native_provider_receipt(f['scope'].project, PURPOSE, p, read_current=lambda: p)
        == 'already-recorded'
    )
    assert original == {v.name: v.read_bytes() for v in tmp_path.iterdir()}
    assert b''.join(raw for name, raw in p.files if name.endswith('.bin')) == wire
    assert p.files[-1][0].endswith('.json')
    assert sha256(wire).hexdigest().encode() in p.files[-1][1]
    with pytest.raises(AutomationPilotDenied):
        publication.publish_native_provider_receipt(
            f['scope'].project, 'network_path_policy', p, read_current=lambda: p
        )


@pytest.mark.parametrize(
    'fault', ['wrong-appointment', 'foreign-provider', 'wrong-result', 'invalid-signature', 'wrong-context']
)
def test_provider_writer_refuses_unqualified_source_before_publication(prepared, fault):
    def modify(p, body):
        if p != PURPOSE:
            return
        field = {
            'wrong-appointment': 'appointment_fingerprint',
            'foreign-provider': 'provider_authority_ref',
            'wrong-result': 'result_fingerprint',
            'wrong-context': 'context_fingerprint',
        }.get(fault)
        if field:
            body[field] = 'a' * 64

    wire = provider_wires(prepared, modify)[PURPOSE]
    if fault == 'invalid-signature':
        wire = wire.replace(b'"signature":"', b'"signature":"00', 1)
    with pytest.raises(AutomationPilotDenied):
        prepare(prepared, wire)


@pytest.mark.parametrize('fault', ['partial', 'drift'])
def test_provider_writer_never_overwrites_or_recovers_uncertain_partial(prepared, tmp_path, monkeypatch, fault):
    f = prepared
    p = prepare(f, provider_wires(f)[PURPOSE])
    monkeypatch.setattr(
        publication, '_open_provider_writer', lambda project, purpose: os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    )
    if fault == 'partial':
        name, raw = p.files[0]
        (tmp_path / name).write_bytes(raw)
    before = {v.name: v.read_bytes() for v in tmp_path.iterdir()}
    with pytest.raises(AutomationPilotDenied):
        publication.publish_native_provider_receipt(
            f['scope'].project, PURPOSE, p, read_current=lambda: p if fault == 'partial' else None
        )
    assert before == {v.name: v.read_bytes() for v in tmp_path.iterdir()}
