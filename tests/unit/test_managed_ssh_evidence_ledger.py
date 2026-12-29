"""Private durable attempt state; all files synthetic and temporary."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from scripts.devcontainer.managed_ssh_evidence_attempt import VerifiedManagedAttempt


def attempt():
    now = datetime.now(UTC)
    return VerifiedManagedAttempt(
        'a' * 64, 'b' * 64, 'c' * 64, 'd' * 64, 'e' * 64, 'f' * 64, now, now + timedelta(seconds=60)
    )


def test_claim_cannot_repeat_even_with_new_nonce(tmp_path):
    from scripts.devcontainer.managed_ssh_evidence_ledger import claim, scope_claimed, state

    tmp_path.chmod(0o700)
    a = attempt()
    assert not scope_claimed(tmp_path, plan=a.plan_ref, cohort=a.cohort_ref, issuer=a.issuer_ref)
    lease = claim(tmp_path, a, now=a.issued_at)
    assert scope_claimed(tmp_path, plan=a.plan_ref, cohort=a.cohort_ref, issuer=a.issuer_ref)
    assert lease.current(a.evidence_ref, now=a.issued_at)
    assert not lease.current('0' * 64, now=a.issued_at)
    assert not lease.current(a.evidence_ref, now=a.expires_at)
    assert state(tmp_path, a) == 'held'
    for other in (a, replace(a, nonce='1' * 64, evidence_ref='2' * 64)):
        with pytest.raises(Exception, match='Managed SSH'):
            claim(tmp_path, other, now=a.issued_at)
    lease.proof_prepared('3' * 64, now=a.issued_at)
    assert not lease.current(a.evidence_ref, now=a.issued_at)
    assert state(tmp_path, a) == 'proof-prepared'
    lease.complete('4' * 64, readback=6)
    assert state(tmp_path, a) == 'complete'
    with pytest.raises(Exception, match='Managed SSH'):
        lease.failed()


@pytest.mark.parametrize('failure', ['permissions', 'symlink', 'tamper', 'short-readback', 'failure'])
def test_ledger_refuses_unsafe_and_incomplete_states(tmp_path, failure):
    from scripts.devcontainer.managed_ssh_evidence_ledger import claim, state

    tmp_path.chmod(0o700)
    a = attempt()
    if failure == 'permissions':
        tmp_path.chmod(0o755)
        with pytest.raises(Exception, match='Managed SSH'):
            claim(tmp_path, a, now=a.issued_at)
        return
    lease = claim(tmp_path, a, now=a.issued_at)
    if failure in ('tamper', 'symlink'):
        marker = next(tmp_path.glob('*.attempt'))
        if failure == 'tamper':
            marker.write_bytes(b'wrong')
        else:
            marker.unlink()
            marker.symlink_to(tmp_path / 'missing')
        assert not lease.current(a.evidence_ref, now=a.issued_at)
        assert state(tmp_path, a) == 'held'
    elif failure == 'short-readback':
        lease.proof_prepared('0' * 64, now=a.issued_at)
        with pytest.raises(Exception, match='Managed SSH'):
            lease.complete('1' * 64, readback=5)
        assert state(tmp_path, a) == 'proof-prepared'
    else:
        lease.failed()
        assert state(tmp_path, a) == 'failed'
        assert not lease.current(a.evidence_ref, now=a.issued_at)


@pytest.mark.parametrize(
    'variant', ['valid', 'late-observation', 'late-qualification', 'wrong-proof', 'already-observed']
)
def test_observation_closes_native_attempt_before_offline_attestation(tmp_path, variant):
    from scripts.devcontainer.managed_ssh_evidence_ledger import claim, state

    tmp_path.chmod(0o700)
    a = attempt()
    lease = claim(tmp_path, a, now=a.issued_at)
    observed = a.expires_at - timedelta(seconds=1)
    proof = 'a' * 64
    if variant == 'late-observation':
        with pytest.raises(Exception, match='Managed SSH'):
            lease.observe_proof(proof, now=a.expires_at)
        return
    lease.observe_proof(proof, now=observed)
    assert not lease.current(a.evidence_ref, now=observed)
    assert lease.public_current(proof, observed_at=observed, now=observed + timedelta(seconds=1))
    assert not lease.public_current('0' * 64, observed_at=observed, now=observed)
    assert not lease.public_current(proof, observed_at=observed, now=observed + timedelta(seconds=61))
    assert state(tmp_path, a) == 'held'
    if variant == 'already-observed':
        with pytest.raises(Exception, match='Managed SSH'):
            lease.observe_proof(proof, now=observed)
        return
    now = observed + timedelta(seconds=61 if variant == 'late-qualification' else 10)
    digest = '0' * 64 if variant == 'wrong-proof' else proof
    if variant == 'valid':
        lease.qualify_observed(digest, now=now)
        assert state(tmp_path, a) == 'proof-prepared'
        lease.complete('b' * 64, readback=6)
        assert state(tmp_path, a) == 'complete'
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            lease.qualify_observed(digest, now=now)
        assert state(tmp_path, a) == 'held'


def test_prewarm_reservation_prevents_duplicate_signature_or_automatic_retry(tmp_path):
    from scripts.devcontainer.managed_ssh_evidence_ledger import claim, reserve_preparation, scope_claimed, state

    tmp_path.chmod(0o700)
    a = attempt()
    kwargs = dict(plan=a.plan_ref, cohort=a.cohort_ref, issuer=a.issuer_ref, nonce=a.nonce)
    reservation = reserve_preparation(tmp_path, **kwargs)
    assert scope_claimed(tmp_path, plan=a.plan_ref, cohort=a.cohort_ref, issuer=a.issuer_ref)
    assert state(tmp_path, a) == 'held'
    with pytest.raises(Exception, match='Managed SSH'):
        reserve_preparation(tmp_path, **kwargs)
    for invalid in (None, '0' * 64):
        with pytest.raises(Exception, match='Managed SSH'):
            claim(tmp_path, a, now=a.issued_at, preparation=invalid)
    lease = claim(tmp_path, a, now=a.issued_at, preparation=reservation)
    assert lease.current(a.evidence_ref, now=a.issued_at)
    with pytest.raises(Exception, match='Managed SSH'):
        claim(tmp_path, a, now=a.issued_at, preparation=reservation)
