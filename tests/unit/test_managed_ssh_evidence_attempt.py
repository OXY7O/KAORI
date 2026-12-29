"""Only an independently signed, current exact cohort may prepare a managed attempt."""

from dataclasses import replace
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.mark.parametrize(
    'mutation',
    ['none', 'cohort', 'issuer', 'source', 'image', 'install', 'nonce', 'expired', 'long', 'extra', 'signer', 'drift'],
)
def test_attempt_exact_signed_boundary(mutation):
    from scripts.devcontainer.managed_ssh_evidence_attempt import verify_managed_attempt

    value, now = selection()
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    signer = Ed25519PrivateKey.generate()
    pin = signer.public_key().public_bytes_raw().hex().encode()
    install = dict(
        schema='kaori.local.managed_ssh_evidence_install.v1',
        state='active',
        purpose='publish-typed-public-ssh-evidence',
        project=PROJECT,
        connection_id=2,
        plan_fingerprint=plan.fingerprint,
        source_sha='a' * 40,
        job_image='sha256:' + 'b' * 64,
        sign_identity_sha256='c' * 64,
        inspect_identity_sha256='d' * 64,
        key_sha256=value.native.deployment.transit.key_sha256,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=30)).isoformat(),
    )

    def sign(payload):
        return canonical_statement(dict(payload=payload, signature=signer.sign(canonical_statement(payload)).hex()))

    raw_install = sign(install)
    from scripts.devcontainer.managed_ssh_evidence_plan import verify_managed_install_permit

    verified = verify_managed_install_permit(
        raw_install,
        pin,
        selection=value,
        plan=plan,
        source=install['source_sha'],
        image=install['job_image'],
        sign_identity_sha256='c' * 64,
        inspect_identity_sha256='d' * 64,
        now=now,
    )
    assert verified
    payload = dict(
        schema='kaori.local.managed_ssh_evidence_attempt.v1',
        state='active',
        purpose='prepare-typed-public-ssh-evidence',
        project=PROJECT,
        connection_id=2,
        plan_fingerprint=plan.fingerprint,
        install_ref=verified.evidence_ref,
        source_sha=install['source_sha'],
        job_image=install['job_image'],
        cohort_ref=value.cohort_ref,
        issuer_evidence_ref=value.issuer_evidence_ref,
        issuer_revision=value.native.selector.issuer_revision,
        attempt_nonce='e' * 64,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(seconds=60)).isoformat(),
    )
    field = {
        'cohort': 'cohort_ref',
        'issuer': 'issuer_evidence_ref',
        'source': 'source_sha',
        'image': 'job_image',
        'install': 'install_ref',
        'nonce': 'attempt_nonce',
    }
    if mutation in field:
        payload[field[mutation]] = 'f' * 64
    elif mutation == 'long':
        payload['expires_at'] = (now + timedelta(seconds=91)).isoformat()
    elif mutation == 'extra':
        payload['approve_grant'] = True
    raw = sign(payload)
    if mutation == 'expired':
        now += timedelta(seconds=60)
    elif mutation == 'signer':
        raw = canonical_statement(
            dict(payload=payload, signature=Ed25519PrivateKey.generate().sign(canonical_statement(payload)).hex())
        )
    elif mutation == 'drift':
        value = replace(value, cohort_ref='0' * 64)
    result = verify_managed_attempt(
        raw,
        raw_install,
        pin,
        selection=value,
        project=PROJECT,
        connection_id=2,
        source=install['source_sha'],
        image=install['job_image'],
        sign_identity_sha256='c' * 64,
        inspect_identity_sha256='d' * 64,
        nonce='e' * 64,
        now=now,
    )
    assert bool(result) == (mutation == 'none')
