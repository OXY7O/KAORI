"""Worker-local one-off combined signature session, no host or broker access."""

from dataclasses import replace
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_combined_technical_result_4800 import _binding
from test_remote_combined_technical_stream_4800 import _combined, _feed
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS, _envelope

from app.infrastructure_automation.remote_combined_technical_result import verify_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedWorkerAuthority,
    CombinedWorkerSession,
    combined_key_offer_statement,
    combined_start_statement,
)


@pytest.fixture
def worker():
    binding = _binding()
    root, reviewer = (Ed25519PrivateKey.generate() for _ in range(2))
    session = CombinedWorkerSession(binding, _TARGETS, 'fixture-task', _NOW, _END)
    offer = session.offer()
    root_public = root.public_key().public_bytes_raw()
    receipt = _envelope(
        {
            'schema': 'kaori.automation.combined_technical_result_key.v1',
            'purpose': 'combined_technical_observation_result',
            'state': 'active',
            'binding': binding.statement(),
            'public_key': offer.public_key.hex(),
            'issued_at': _NOW.isoformat(),
            'expires_at': _END.isoformat(),
        },
        root,
    )
    authority = CombinedWorkerAuthority(
        binding.statement()['parameter_fingerprint'],
        'fixture-task',
        root_public,
        receipt,
        reviewer.public_key().public_bytes_raw(),
        'a' * 64,
    )
    statement = combined_start_statement(binding, 'fixture-task', authority, _NOW, _END)
    proof = reviewer.sign(statement)
    state = [authority]
    return binding, root, reviewer, session, offer, state, statement, proof


def test_worker_key_offer_and_start_bind_one_combined_result(worker):
    binding, root, _reviewer, session, offer, state, statement, proof = worker
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    Ed25519PublicKey.from_public_bytes(offer.public_key).verify(
        offer.signature, combined_key_offer_statement(binding, 'fixture-task', offer.public_key, _NOW, _END)
    )
    assert session.accept_start(statement, proof, read_current=lambda: state[0], now=_NOW)
    assert not session.accept_start(statement, proof, read_current=lambda: state[0], now=_NOW)
    wire = session.finish(
        _feed(_combined()).finish(status='successful', rc=0),
        read_current=lambda: state[0],
        clock=lambda: _NOW + timedelta(seconds=1),
    )
    assert wire
    verified = verify_combined_technical_handoff(
        wire,
        binding=binding,
        targets=_TARGETS,
        root_key=root.public_key(),
        receipt_wire=state[0].receipt_wire,
        not_before=_NOW,
        not_after=_END,
        now=_NOW + timedelta(seconds=2),
    )
    assert len(verified.review.hosts) == 3 and verified.full_preflight_verified is False
    assert (
        session.finish(
            _feed(_combined()).finish(status='successful', rc=0),
            read_current=lambda: state[0],
            clock=lambda: _NOW + timedelta(seconds=2),
        )
        is None
    )


def test_worker_cannot_finish_before_independent_start(worker):
    _binding_value, _root, _reviewer, session, _offer, state, _statement, _proof = worker
    assert (
        session.finish(
            _feed(_combined()).finish(status='successful', rc=0), read_current=lambda: state[0], clock=lambda: _NOW
        )
        is None
    )


@pytest.mark.parametrize('drift', ['proof', 'purpose', 'root_reuses_reviewer', 'task', 'expired', 'missing'])
def test_wrong_or_expired_start_authority_is_denied(worker, drift):
    _binding_value, root, _reviewer, session, _offer, state, statement, proof = worker
    if drift == 'proof':
        proof = bytes(64)
    elif drift == 'purpose':
        statement = statement.replace(b'combined_technical_start', b'facts_start')
    elif drift == 'root_reuses_reviewer':
        state[0] = replace(state[0], reviewer_public_key=root.public_key().public_bytes_raw())
    elif drift == 'task':
        state[0] = replace(state[0], task_id='foreign')
    elif drift == 'missing':
        state[0] = None
    assert not session.accept_start(
        statement, proof, read_current=lambda: state[0], now=_END if drift == 'expired' else _NOW
    )


def test_revoke_between_result_signature_and_readback_denies_and_consumes_session(worker):
    _binding_value, _root, _reviewer, session, _offer, state, statement, proof = worker
    assert session.accept_start(statement, proof, read_current=lambda: state[0], now=_NOW)
    calls = 0

    def read():
        nonlocal calls
        calls += 1
        return state[0] if calls == 1 else None

    review = _feed(_combined()).finish(status='successful', rc=0)
    assert session.finish(review, read_current=read, clock=lambda: _NOW + timedelta(seconds=1)) is None
    assert session.finish(review, read_current=lambda: state[0], clock=lambda: _NOW + timedelta(seconds=1)) is None
