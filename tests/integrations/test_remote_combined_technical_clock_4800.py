"""Independently signed clock-reference fixture, no runtime key issuance."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_combined_technical_result_4800 import _binding
from test_remote_combined_technical_stream_4800 import _combined, _feed
from test_remote_combined_technical_witness_4800 import make_appointment
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS, _envelope

from app.infrastructure_automation.remote_combined_technical_result import build_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_summary import qualify_combined_technical_summary
from app.infrastructure_automation.remote_combined_technical_witness import verify_combined_technical_clock_witness
from app.infrastructure_automation.remote_combined_technical_witness_authority import CLOCK_PURPOSE
from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def clock_fixture():
    context = _context()
    binding = replace(_binding(), target_review_fingerprint=context.fingerprint(_TARGETS))
    root, child, observer = (Ed25519PrivateKey.generate() for _ in range(3))
    receipt = _envelope(
        {
            'schema': 'kaori.automation.combined_technical_result_key.v1',
            'purpose': 'combined_technical_observation_result',
            'state': 'active',
            'binding': binding.statement(),
            'public_key': child.public_key().public_bytes_raw().hex(),
            'issued_at': _NOW.isoformat(),
            'expires_at': _END.isoformat(),
        },
        root,
    )
    epoch = int(_NOW.timestamp() * 1000)
    events = _combined()
    for index in (1, 4, 7):
        events[index]['event_data']['res']['clock'] = {
            'state': 'observed',
            'synchronized': True,
            'observed_epoch_ms': epoch + 500,
        }
    wire = build_combined_technical_handoff(
        _feed(events).finish(status='successful', rc=0),
        binding=binding,
        targets=_TARGETS,
        sign=child.sign,
        verification_key=child.public_key(),
        issued_at=_NOW + timedelta(seconds=2),
        expires_at=_END,
    )
    payload = {
        'schema': 'kaori.automation.combined_technical_clock_reference.v1',
        'purpose': 'independent_clock_reference',
        'binding': binding.statement(),
        'result_fingerprint': sha256(wire).hexdigest(),
        'reference_authority_ref': 'b' * 64,
        'reference_synchronized': True,
        'windows': [
            {'asset_id': t.asset_id, 'before_epoch_ms': epoch, 'after_epoch_ms': epoch + 1000} for t in _TARGETS
        ],
        'issued_at': (_NOW + timedelta(seconds=2)).isoformat(),
        'expires_at': _END.isoformat(),
    }
    return context, binding, root, child, observer, receipt, wire, payload


def _clock(fixture, **changes):
    _context_value, binding, _root, _child, observer, _receipt, wire, payload = fixture
    args = {
        'binding': binding,
        'targets': _TARGETS,
        'result_fingerprint': sha256(wire).hexdigest(),
        'reference_authority_ref': 'b' * 64,
        'observer_key': observer.public_key(),
        'not_before': _NOW,
        'not_after': _END,
        'now': _NOW + timedelta(seconds=3),
    }
    args.update(changes)
    return verify_combined_technical_clock_witness(args.pop('wire', _envelope(payload, observer)), **args)


def test_exact_signed_clock_window_is_separate_from_worker_local_time(clock_fixture):
    witness = _clock(clock_fixture)
    assert len(witness.fingerprint) == 64
    assert len(witness.windows) == 3
    assert witness.execution_authorized is False


@pytest.mark.parametrize(
    'change',
    [
        lambda p: p.update(purpose='combined_technical_observation_result'),
        lambda p: p.update(schema='kaori.automation.technical_clock_reference.v1'),
        lambda p: p.update(reference_synchronized=False),
        lambda p: p.update(result_fingerprint='c' * 64),
        lambda p: p.update(reference_authority_ref='c' * 64),
        lambda p: p['windows'][1].update(asset_id=p['windows'][0]['asset_id']),
        lambda p: p['windows'][1].update(after_epoch_ms=p['windows'][1]['before_epoch_ms'] + 6000),
        lambda p: p['windows'][1].update(before_epoch_ms=p['windows'][1]['before_epoch_ms'] - 1),
        lambda p: p.update(expires_at=(_END + timedelta(seconds=1)).isoformat()),
    ],
)
def test_clock_reference_drift_fails_even_with_valid_signature(clock_fixture, change):
    *_, observer, _receipt, _wire, payload = clock_fixture
    change(payload)
    with pytest.raises(AutomationPilotDenied):
        _clock(clock_fixture, wire=_envelope(payload, observer))


def test_summary_accepts_clock_only_from_distinct_independent_witness(clock_fixture):
    context, binding, root, child, observer, receipt, wire, payload = clock_fixture
    kwargs = dict(
        context=context,
        binding=binding,
        targets=_TARGETS,
        root_key=root.public_key(),
        receipt_wire=receipt,
        not_before=_NOW,
        not_after=_END,
        now=_NOW + timedelta(seconds=3),
        witness_appointment=make_appointment(binding, {CLOCK_PURPOSE: observer}, {CLOCK_PURPOSE: 'b' * 64}),
    )
    observed = qualify_combined_technical_summary(
        wire,
        **kwargs,
        clock_reference_wire=_envelope(payload, observer),
        clock_observer_key=observer.public_key(),
        clock_reference_authority_ref='b' * 64,
    )
    assert observed['clock_status'] == 'observed_within_bound'
    assert observed['clock_reference_fingerprint']
    assert 'clock_reference' not in observed['independent_requirements']
    assert observed['full_preflight_verified'] is False
    with pytest.raises(AutomationPilotDenied):
        qualify_combined_technical_summary(
            wire,
            **kwargs,
            clock_reference_wire=_envelope(payload, child),
            clock_observer_key=child.public_key(),
            clock_reference_authority_ref='b' * 64,
        )
