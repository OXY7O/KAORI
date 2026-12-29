"""Controller observation qualifies installed role scope and owner request without provider I/O."""

import base64
from datetime import timedelta
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.mark.parametrize(
    'failure',
    [
        'none',
        'no-request',
        'bad-install',
        'wrong-source',
        'extra',
        'history-unqualified',
        'history-overlap',
        'wrong-request',
    ],
)
def test_observe_installed_returns_only_current_eligible_request(failure, monkeypatch):
    from scripts.devcontainer import managed_ssh_evidence_observe as observe

    value, now = selection()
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
        key_sha256=value.native.deployment.transit.key_sha256,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=30)).isoformat(),
    )
    raw = canonical_statement(dict(payload=install, signature=root.sign(canonical_statement(install)).hex()))
    packet = dict(
        schema='kaori.local.managed_ssh_observe.v1',
        project=PROJECT,
        connection_id=2,
        source=install['source_sha'],
        image=install['job_image'],
        identity_pins=['c' * 64, 'd' * 64],
        install=base64.b64encode(raw).decode(),
    )
    if failure == 'bad-install':
        packet['install'] = base64.b64encode(b'invalid').decode()
    if failure == 'wrong-source':
        packet['source'] = '0' * 40
    if failure == 'extra':
        packet['token'] = 'not allowed'
    monkeypatch.setattr(observe, 'qualify_current_publication_selection', lambda **kw: value)
    monkeypatch.setattr(observe, '_read_authority_file', lambda _: pin)
    monkeypatch.setattr(
        observe, 'credential_evidence_history', lambda *a, **kw: None if failure == 'history-unqualified' else ()
    )
    monkeypatch.setattr(
        observe,
        'credential_publication_name',
        lambda *a, **kw: None if failure == 'history-overlap' else 'credential-fixture.json',
    )
    rollbacks = []
    monkeypatch.setattr(
        observe, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: rollbacks.append(True)))
    )
    request = {
        'cohort_ref': '0' * 64 if failure == 'wrong-request' else value.cohort_ref,
        'issuer_ref': value.issuer_evidence_ref,
        'nonce': 'e' * 64,
    }
    monkeypatch.setattr(observe, 'current_managed_request', lambda **kw: None if failure == 'no-request' else request)
    if failure in ('none', 'no-request', 'history-overlap'):
        result = observe.observe_installed(canonical_statement(packet), now=now)
        assert result['publication_ready'] == (failure != 'history-overlap')
        assert result['request'] == (request if failure == 'none' else None)
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            observe.observe_installed(canonical_statement(packet), now=now)
    assert rollbacks
