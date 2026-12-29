"""Independent public attestation and append-only handoff tests."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement, provider_credential_version_statement
from app.secrets_pki.issuer_authority import credential_evidence_name, deployment_identity_ref
from scripts.devcontainer.managed_ssh_evidence_attempt import verify_managed_attempt
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan, verify_managed_install_permit
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.fixture
def public_fixture():
    value, now = selection()
    issuer = Ed25519PrivateKey.generate()
    public = issuer.public_key().public_bytes_raw()
    deployment = value.native.deployment
    binding = replace(deployment.transit, key_sha256=sha256(public).hexdigest())
    scope = replace(deployment.scope, deployment_ref=deployment_identity_ref(deployment.scope, binding))
    native = replace(
        value.native,
        deployment=replace(deployment, transit=binding, scope=scope),
        selector=replace(value.native.selector, deployment_ref=scope.deployment_ref),
    )
    value = replace(value, native=native, verification_key_hex=public.hex())
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    root = Ed25519PrivateKey.generate()
    pin = root.public_key().public_bytes_raw().hex().encode()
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
        key_sha256=binding.key_sha256,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=30)).isoformat(),
    )

    def sign(payload):
        return canonical_statement(dict(payload=payload, signature=root.sign(canonical_statement(payload)).hex()))

    raw_install = sign(install)
    args = dict(
        selection=value,
        source=install['source_sha'],
        image=install['job_image'],
        sign_identity_sha256='c' * 64,
        inspect_identity_sha256='d' * 64,
        now=now,
    )
    verified = verify_managed_install_permit(raw_install, pin, plan=plan, **args)
    assert verified
    nonce = 'e' * 64
    raw_attempt = sign(
        dict(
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
            issuer_revision=native.selector.issuer_revision,
            attempt_nonce=nonce,
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(seconds=60)).isoformat(),
        )
    )
    attempt = verify_managed_attempt(
        raw_attempt, raw_install, pin, project=PROJECT, connection_id=2, nonce=nonce, **args
    )
    assert attempt
    statement = provider_credential_version_statement(
        native.selector, issued_at=value.issued_at, expires_at=value.expires_at
    )
    payload = dict(
        schema='kaori.secrets.typed_credential_evidence.v1',
        state='active',
        deployment_evidence_ref=native.deployment.evidence_ref,
        issuer_evidence_ref=value.issuer_evidence_ref,
        key_sha256=binding.key_sha256,
        statement_sha256=sha256(statement).hexdigest(),
        issuer_signature=issuer.sign(statement).hex(),
        source_owner_id=native.deployment.source_owner_id,
        checker_id=native.deployment.checker_id,
        issued_at=value.issued_at.isoformat(),
        expires_at=value.expires_at.isoformat(),
    )
    return value, now, root, pin, raw_install, raw_attempt, attempt, install, payload


@pytest.mark.parametrize(
    'failure',
    [
        'none',
        'wrong-proof',
        'wrong-attestation',
        'wrong-artifact',
        'wrong-install',
        'short-readback',
        'lost-cohort',
        'replay',
    ],
)
def test_handoff_stops_without_exact_public_and_six_readback(public_fixture, tmp_path, monkeypatch, failure):
    from scripts.devcontainer import managed_ssh_evidence_publication as managed
    from scripts.devcontainer.managed_ssh_evidence_ledger import state

    value, now, root, pin, raw_install, raw_attempt, attempt, install, payload = public_fixture
    tmp_path.chmod(0o700)
    calls = []
    if failure == 'wrong-proof':
        payload['issuer_signature'] = '0' * 128

    def prepare(**kwargs):
        calls.append('prepare')
        assert kwargs['reservation_current'](attempt.evidence_ref)
        return canonical_statement(payload)

    def attest(raw):
        calls.append('attest')
        return (Ed25519PrivateKey.generate() if failure == 'wrong-attestation' else root).sign(raw)

    def finalize(raw, sig):
        import json

        calls.append('finalize')
        return credential_evidence_name(value.native.selector), canonical_statement(
            dict(payload=json.loads(raw), signature=sig.hex())
        ) + (b' ' if failure == 'wrong-artifact' else b'')

    def publish(name, artifact, raw, signature):
        calls.append('publish')
        return '0' * 64 if failure == 'wrong-install' else sha256(artifact).hexdigest()

    def readback(digest):
        calls.append('readback')
        return 5 if failure == 'short-readback' else 6

    def qualify():
        return replace(value, cohort_ref='0' * 64) if failure == 'lost-cohort' and 'prepare' in calls else value

    monkeypatch.setattr(managed, '_prepare_managed_proof', prepare)
    kwargs = dict(
        original=value,
        raw_attempt=raw_attempt,
        raw_install=raw_install,
        pin=pin,
        project=PROJECT,
        connection_id=2,
        source=install['source_sha'],
        image=install['job_image'],
        identity_pins=('c' * 64, 'd' * 64),
        nonce=attempt.nonce,
        directory=tmp_path,
        qualify=qualify,
        publication_ready=lambda: True,
        attest=attest,
        finalize=finalize,
        publish=publish,
        readback=readback,
        transport=object(),
        login=lambda _: None,
        clock=lambda: now,
    )
    if failure in ('none', 'replay'):
        assert len(managed.run_managed_publication(**kwargs)) == 64
        assert state(tmp_path, attempt) == 'complete'
        if failure == 'replay':
            calls.clear()
            with pytest.raises(Exception, match='Managed SSH'):
                managed.run_managed_publication(**kwargs)
            assert not calls
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            managed.run_managed_publication(**kwargs)
        assert state(tmp_path, attempt) == 'failed'
        if failure in ('wrong-proof', 'lost-cohort'):
            assert 'attest' not in calls
        if failure in ('wrong-proof', 'wrong-attestation', 'wrong-artifact', 'lost-cohort'):
            assert 'publish' not in calls
