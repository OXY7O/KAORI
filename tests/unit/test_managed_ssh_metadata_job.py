"""Metadata key creation and collector job; all paths and tokens synthetic."""

import base64
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric import rsa

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_protocol import frame
from scripts.devcontainer.managed_ssh_metadata_exchange import ACK, RESULT, START
from scripts.devcontainer.managed_ssh_metadata_plan import metadata_plan
from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


def test_prepare_returns_only_public_metadata_identity(authority, tmp_path, monkeypatch):  # noqa: F811
    from scripts.devcontainer import managed_ssh_metadata_job as job

    issuer, receipt, now, root = authority
    plan = metadata_plan(issuer, receipt, now=now)
    tmp_path.chmod(0o700)
    job.prepare_metadata_root(tmp_path)
    monkeypatch.setattr(job, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(
        job, 'qualify_metadata_packet', lambda *a, **k: SimpleNamespace(issuer=issuer, receipt=receipt, plan=plan)
    )
    result = job.prepare_job({'fixture': True}, now=now)
    assert set(result) == {'schema', 'plan_ref', 'public', 'payload'}
    assert result['plan_ref'] == plan.fingerprint and set(result['public']) == {'public_der', 'public_sha256'}
    assert result['payload']['identity_pin'] == result['public']['public_sha256']


def test_collector_returns_only_count_after_retirement(authority, monkeypatch):  # noqa: F811
    from hashlib import sha256

    from scripts.devcontainer import managed_ssh_metadata_job as job
    from scripts.devcontainer.managed_ssh_evidence_install import _public_pin
    from scripts.devcontainer.managed_ssh_metadata_plan import metadata_payload

    issuer, receipt, _, root = authority
    now = datetime.now(UTC)
    from dataclasses import replace

    issuer = replace(issuer, issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1))
    plan = metadata_plan(issuer, receipt, now=now)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    ident = _public_pin(key.public_key())
    payload = metadata_payload(issuer, receipt, ident, now=now)
    raw = canonical_statement({'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()})
    ref = sha256(raw).hexdigest()
    packet = SimpleNamespace(issuer=issuer, receipt=receipt, plan=plan, pin=root.public_key().public_bytes_raw())
    monkeypatch.setattr(job, 'qualify_metadata_packet', lambda *a, **k: packet)
    monkeypatch.setattr(job, '_protected_runtime_key', lambda _: key)
    monkeypatch.setattr(job, '_transport', lambda: None)

    def lease(**kwargs):
        assert kwargs['authority_current']() is True
        return kwargs['collect']('fixture-child', lambda: True)

    monkeypatch.setattr(job, 'with_metadata_child', lease)
    request = {
        'schema': START,
        'packet': {'fixture': True},
        'permit': base64.b64encode(raw).decode(),
        'identity_pin': ident,
        'deadline': (now + timedelta(seconds=149)).isoformat(),
    }
    read = BytesIO(canonical_statement({'schema': ACK, 'permit_ref': ref, 'count': 2}) + b'\n')
    written = BytesIO()
    job.collect_job(request, read, written)
    written.seek(0)
    first = frame(written)
    final = frame(written)
    assert first['token'] == 'fixture-child'
    assert final == {'schema': RESULT, 'permit_ref': ref, 'count': 2, 'retired': True}
    assert frame(written) is None
