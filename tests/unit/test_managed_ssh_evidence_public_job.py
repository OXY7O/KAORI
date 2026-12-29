"""Managed offline proof qualification and bounded append-only writer handoff."""

import base64
import io
from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest

from app.common.credential_version_proof import canonical_statement
from tests.unit.test_managed_ssh_evidence_publication import public_fixture  # noqa: F401, F811


def enc(raw):
    return base64.b64encode(raw).decode('ascii')


@pytest.mark.parametrize('variant', ['valid', 'extra', 'future', 'stale', 'wrong-proof', 'wrong-permit', 'wrong-ref'])
def test_independent_public_job_qualification(public_fixture, monkeypatch, variant):  # noqa: F811
    from scripts.devcontainer import managed_ssh_evidence_public_job as job

    value, now, _, pin, install, _, attempt, _, payload = public_fixture
    packet = SimpleNamespace(
        selection=value,
        attempt=attempt,
        pin=pin,
        raw_install=install,
        project='fixture',
        connection_id=2,
        source='a' * 40,
        image='sha256:' + 'b' * 64,
        identity_pins=('c' * 64, 'd' * 64),
    )
    observed = now if variant not in ('future', 'stale') else now + timedelta(seconds=1 if variant == 'future' else -61)
    raw = canonical_statement(payload if variant != 'wrong-proof' else {**payload, 'issuer_signature': '0' * 128})
    message = {
        'schema': job.SCHEMA,
        'packet': enc(b'fixture'),
        'payload': enc(raw),
        'proof_observed_at': observed.isoformat(),
        'attempt_ref': attempt.evidence_ref,
    }
    if variant == 'extra':
        message['token'] = 'not allowed'
    if variant == 'wrong-ref':
        message['attempt_ref'] = '0' * 64
    monkeypatch.setattr(job, 'verify_packet', lambda *a, **kw: packet)
    monkeypatch.setattr(job, 'managed_evidence_plan', lambda *a, **kw: object())
    monkeypatch.setattr(
        job,
        'verify_managed_install_permit',
        lambda *a, **kw: None if variant == 'wrong-permit' else SimpleNamespace(evidence_ref=attempt.install_ref),
    )
    if variant == 'valid':
        assert job.qualify_public_job(message, now=now)[1] == raw
        assert job.qualification_result(packet, raw)['payload_ref'] == sha256(raw).hexdigest()
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            job.qualify_public_job(message, now=now)


@pytest.mark.parametrize('variant', ['valid', 'wrong-nonce', 'extra', 'bad-artifact'])
def test_live_validator_frame(monkeypatch, variant):
    from scripts.devcontainer import managed_ssh_evidence_public_job as job

    nonce = 'a' * 32
    monkeypatch.setattr(job.secrets, 'token_hex', lambda _: nonce)
    response = {
        'schema': job.VALIDATION_RESPONSE,
        'nonce': nonce,
        'name': 'credential-fixture.json',
        'artifact': enc(b'artifact'),
    }
    if variant == 'wrong-nonce':
        response['nonce'] = 'b' * 32
    elif variant == 'extra':
        response['token'] = 'invalid'
    elif variant == 'bad-artifact':
        response['artifact'] = 'invalid!'
    writer = io.BytesIO()
    reader = io.BytesIO(canonical_statement(response) + b'\n')
    if variant == 'valid':
        assert job.live_validator(reader, writer) == ('credential-fixture.json', b'artifact')
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            job.live_validator(reader, writer)


@pytest.mark.parametrize('variant', ['valid', 'extra', 'bad-status', 'bad-bundle'])
def test_status_job_is_public_only(public_fixture, monkeypatch, variant):  # noqa: F811
    from scripts.devcontainer import managed_ssh_evidence_public_job as job
    from scripts.ssh_evidence_delegation import serialize_intake

    value, now, _, _, raw_install, _, _, install, _ = public_fixture
    message = {
        'schema': job.STATUS,
        'bundle': enc(serialize_intake(2, value)),
        'install': enc(raw_install),
        'project': install['project'],
        'connection_id': 2,
        'source': install['source_sha'],
        'image': install['job_image'],
        'identity_pins': ['c' * 64, 'd' * 64],
        'cluster': value.native.deployment.transit.cluster_id,
        'status': 'idle',
    }
    calls = []
    monkeypatch.setattr(job, 'validate_intake', lambda *a, **kw: value)
    monkeypatch.setattr(job, 'publish_controller_status', lambda **kw: calls.append(kw) or 'a' * 64)
    if variant == 'extra':
        message['token'] = 'invalid'
    if variant == 'bad-status':
        message['status'] = 'approved'
    if variant == 'bad-bundle':
        message['bundle'] = 'bad'
    if variant == 'valid':
        assert job.publish_status(message, now=now)['status_ref'] == 'a' * 64
        assert calls[0]['selection'] == value
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            job.publish_status(message, now=now)
        assert not calls
