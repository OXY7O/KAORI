"""Managed producer continuity tests; no active controller or provider."""

from dataclasses import replace
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan, verify_managed_install_permit
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.mark.parametrize('change', ['none', 'cohort', 'issuer', 'native', 'expired', 'lost-reservation', 'post-drift'])
def test_managed_producer_requalifies_original_before_and_after_leases(change, monkeypatch):
    from scripts.devcontainer import managed_ssh_evidence_producer as producer

    value, now = selection()
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    root = Ed25519PrivateKey.generate()
    pin = root.public_key().public_bytes_raw().hex().encode()
    source = 'a' * 40
    image = 'sha256:' + 'b' * 64
    pins = ('c' * 64, 'd' * 64)
    install = dict(
        schema='kaori.local.managed_ssh_evidence_install.v1',
        state='active',
        purpose='publish-typed-public-ssh-evidence',
        project=PROJECT,
        connection_id=2,
        plan_fingerprint=plan.fingerprint,
        source_sha=source,
        job_image=image,
        sign_identity_sha256=pins[0],
        inspect_identity_sha256=pins[1],
        key_sha256=value.native.deployment.transit.key_sha256,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=30)).isoformat(),
    )

    def sign(payload):
        return canonical_statement(dict(payload=payload, signature=root.sign(canonical_statement(payload)).hex()))

    raw_install = sign(install)
    proof = verify_managed_install_permit(
        raw_install,
        pin,
        selection=value,
        plan=plan,
        source=source,
        image=image,
        sign_identity_sha256=pins[0],
        inspect_identity_sha256=pins[1],
        now=now,
    )
    assert proof
    raw = sign(
        dict(
            schema='kaori.local.managed_ssh_evidence_attempt.v1',
            state='active',
            purpose='prepare-typed-public-ssh-evidence',
            project=PROJECT,
            connection_id=2,
            plan_fingerprint=plan.fingerprint,
            install_ref=proof.evidence_ref,
            source_sha=source,
            job_image=image,
            cohort_ref=value.cohort_ref,
            issuer_evidence_ref=value.issuer_evidence_ref,
            issuer_revision=value.native.selector.issuer_revision,
            attempt_nonce='e' * 64,
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=60)).isoformat(),
        )
    )
    calls = []
    advanced = now + timedelta(seconds=1)
    fresh = replace(value, issued_at=advanced, expires_at=value.expires_at + timedelta(seconds=1))
    if change == 'cohort':
        fresh = replace(fresh, cohort_ref='f' * 64)
    if change == 'issuer':
        fresh = replace(fresh, issuer_evidence_ref='f' * 64)
    if change == 'native':
        fresh = replace(fresh, native=replace(value.native, path='wrong'))
    if change == 'expired':
        advanced = now + timedelta(seconds=60)

    def qualify():
        return replace(fresh, cohort_ref='f' * 64) if change == 'post-drift' and 'producer' in calls else fresh

    def leased(**kwargs):
        calls.append('lease')
        assert kwargs['plan'] == plan
        return kwargs['produce']('sign-token', 'inspect-token', kwargs['authority_current'])

    def prepare(*args, **kwargs):
        calls.append('producer')
        assert kwargs['managed_selection'] == value
        assert kwargs['operation_current']()
        return b'public-readback'

    monkeypatch.setattr(producer, '_with_managed_evidence_children', leased)
    monkeypatch.setattr(producer, '_prepare_exact_openbao_transit', prepare)
    kwargs = dict(
        original=value,
        raw_attempt=raw,
        raw_install=raw_install,
        pin=pin,
        project=PROJECT,
        connection_id=2,
        source=source,
        image=image,
        identity_pins=pins,
        nonce='e' * 64,
        qualify=qualify,
        reservation_current=lambda ref: change != 'lost-reservation' and len(ref) == 64,
        transport=object(),
        login=lambda role: 'unused',
        clock=lambda: advanced,
    )
    if change == 'none':
        assert producer._prepare_managed_proof(**kwargs) == b'public-readback'
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            producer._prepare_managed_proof(**kwargs)
        if change != 'post-drift':
            assert not calls
