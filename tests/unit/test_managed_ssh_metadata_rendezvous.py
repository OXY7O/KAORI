"""Single recovery ceremony: ready/continuation cannot be replayed or substituted."""

from datetime import timedelta

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_metadata_plan import metadata_plan
from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


@pytest.mark.parametrize('variant', ['valid', 'wrong-session', 'wrong-permit', 'extra', 'stale'])
def test_ready_is_exact_and_fresh(authority, variant):  # noqa: F811
    from scripts.devcontainer.managed_ssh_metadata_rendezvous import ready_payload, verify_ready

    issuer, receipt, now, _ = authority
    plan = metadata_plan(issuer, receipt, now=now)
    ready = ready_payload('a' * 64, 'b' * 64, plan.fingerprint, now=now)
    if variant == 'wrong-session':
        ready['session_ref'] = 'c' * 64
    if variant == 'wrong-permit':
        ready['metadata_ref'] = 'c' * 64
    if variant == 'extra':
        ready['token'] = 'forbidden'
    if variant == 'stale':
        now += timedelta(seconds=61)
    if variant == 'valid':
        assert verify_ready(ready, 'a' * 64, 'b' * 64, plan.fingerprint, now=now) == ready
    else:
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            verify_ready(ready, 'a' * 64, 'b' * 64, plan.fingerprint, now=now)


@pytest.mark.parametrize(
    'variant',
    [
        'valid',
        'legacy',
        'wrong-proof',
        'wrong-session',
        'wrong-count',
        'expired',
        'tampered',
        'old-collection',
        'wrong-mode',
        'tampered-mode',
    ],
)
def test_signed_continuation_binds_ready_proof_and_fresh_count(authority, variant):  # noqa: F811
    from scripts.devcontainer.managed_ssh_metadata_rendezvous import (
        continuation_payload,
        ready_payload,
        verify_continuation,
    )

    issuer, receipt, now, root = authority
    plan = metadata_plan(issuer, receipt, now=now)
    ready = ready_payload('a' * 64, 'b' * 64, plan.fingerprint, now=now)
    proof = {'schema': 'fixture-proof', 'public': 'independent'}
    collected = now + timedelta(seconds=20)
    issued = now + timedelta(seconds=40)
    body = continuation_payload(
        ready,
        proof,
        2,
        collected_at=collected,
        issuer_expiry=issuer.expires_at,
        now=issued,
        require_existing=variant in ('legacy', 'tampered-mode'),
    )
    if variant == 'wrong-session':
        body['session_ref'] = 'c' * 64
    if variant == 'wrong-count':
        body['count'] = 0
    if variant == 'old-collection':
        body['collected_at'] = (now - timedelta(seconds=1)).isoformat()
    if variant == 'wrong-mode':
        body['require_existing'] = 1
    signature = root.sign(canonical_statement(body)).hex()
    if variant == 'tampered-mode':
        body['require_existing'] = False
    if variant == 'tampered':
        signature = '0' * 128
    raw = canonical_statement({'payload': body, 'signature': signature})
    if variant == 'wrong-proof':
        proof = {'schema': 'fixture-proof', 'public': 'different'}
    if variant == 'expired':
        issued += timedelta(minutes=5)
    if variant in ('valid', 'legacy'):
        assert (
            verify_continuation(
                raw, root.public_key().public_bytes_raw(), ready, proof, issuer_expiry=issuer.expires_at, now=issued
            )
            == body
        )
    else:
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            verify_continuation(
                raw, root.public_key().public_bytes_raw(), ready, proof, issuer_expiry=issuer.expires_at, now=issued
            )
