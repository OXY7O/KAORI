"""Canonical workspace verifier uses a rollback-only fresh selection per exchange."""

import base64
import io
from types import SimpleNamespace

import pytest

from app.common.credential_version_proof import canonical_statement
from tests.unit.test_managed_ssh_evidence_plan import selection


@pytest.mark.parametrize('failure', ['none', 'wrong-ref', 'drift', 'unknown', 'extra'])
def test_currentness_workspace_exchange(failure, monkeypatch):
    from scripts.devcontainer import managed_ssh_evidence_workspace_job as job

    original, now = selection()
    ref = 'a' * 64
    packet = SimpleNamespace(
        selection=original, attempt=SimpleNamespace(evidence_ref=ref), connection_id=2, bundle=b'fixture'
    )
    responses = []
    monkeypatch.setattr(job, 'verify_workspace_packet', lambda *a, **k: packet)

    def current(*a, **k):
        responses.append('qualified')
        if failure == 'drift' and len(responses) > 1:
            raise ValueError('fixture currentness lost')
        return packet

    monkeypatch.setattr(job, 'verify_workspace_packet', current)
    messages = [
        {'schema': job.START, 'packet': base64.b64encode(b'fixture').decode(), 'attempt_ref': ref},
        {'schema': job.REQUEST, 'sequence': 1, 'attempt_ref': ref, 'operation': 'current'},
        {'schema': job.REQUEST, 'sequence': 2, 'attempt_ref': ref, 'operation': 'close'},
    ]
    if failure == 'wrong-ref':
        messages[1]['attempt_ref'] = '0' * 64
    if failure == 'unknown':
        messages[1]['operation'] = 'read-secret'
    if failure == 'extra':
        messages[1]['token'] = 'not allowed'
    reader = io.BytesIO(b''.join(canonical_statement(m) + b'\n' for m in messages))
    writer = io.BytesIO()
    if failure == 'none':
        job.workspace_job(reader, writer)
        assert responses == ['qualified', 'qualified']
        assert len(writer.getvalue().splitlines()) == 2
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            job.workspace_job(reader, writer)


@pytest.mark.parametrize('variant', ['valid', 'extra', 'bad-encoding', 'unknown'])
def test_workspace_observation_frame(variant, monkeypatch):
    from scripts.devcontainer import managed_ssh_evidence_workspace_job as job

    result = {'schema': 'kaori.local.managed_ssh_observation.v1', 'publication_ready': False, 'request': None}
    calls = []

    def observe(raw, *, now):
        calls.append(raw)
        return result

    monkeypatch.setattr(job, 'observe_installed', observe)
    message = {'schema': job.OBSERVE, 'packet': base64.b64encode(b'fixture').decode()}
    if variant == 'extra':
        message['token'] = 'invalid'
    elif variant == 'bad-encoding':
        message['packet'] = 'invalid!'
    elif variant == 'unknown':
        message['schema'] = 'read-private-key'
    reader = io.BytesIO(canonical_statement(message) + b'\n')
    writer = io.BytesIO()
    if variant == 'valid':
        job.workspace_job(reader, writer)
        assert calls == [b'fixture']
        assert writer.getvalue() == canonical_statement(result) + b'\n'
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            job.workspace_job(reader, writer)
        assert not calls


@pytest.mark.parametrize('variant', ['finalize', 'readback', 'stale', 'future', 'extra', 'wrong-digest'])
def test_postproof_public_only_workspace(variant, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from scripts.devcontainer import managed_ssh_evidence_workspace_job as job

    now = datetime.now(UTC)
    observed = (
        now + timedelta(seconds=1)
        if variant == 'future'
        else now - timedelta(seconds=61)
        if variant == 'stale'
        else now
    )
    ref = 'a' * 64
    packet = SimpleNamespace(attempt=SimpleNamespace(evidence_ref=ref), selection=object(), connection_id=2)
    calls = []
    monkeypatch.setattr(job, 'verify_workspace_packet', lambda *a, **kw: packet)
    monkeypatch.setattr(job, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: None)))
    monkeypatch.setattr(
        job,
        'finalize_public',
        lambda *a, **kw: calls.append('finalize') or {'name': 'credential-example.json', 'artifact': 'evidence'},
    )
    monkeypatch.setattr(job, 'readback_managed_evidence', lambda *a, **kw: calls.append('readback') or 6)
    mode = 'readback' if variant in ('readback', 'wrong-digest') else 'finalize'
    message = {
        'schema': job.PUBLIC_FINISH,
        'operation': mode,
        'packet': base64.b64encode(b'fixture').decode(),
        'attempt_ref': ref,
        'proof_observed_at': observed.isoformat(),
    }
    if mode == 'readback':
        message['digest'] = '0' * 64 if variant == 'readback' else 'bad'
    else:
        message.update(payload=base64.b64encode(b'public').decode(), signature='a' * 128)
    if variant == 'extra':
        message['token'] = 'not allowed'
    reader = io.BytesIO(canonical_statement(message) + b'\n')
    writer = io.BytesIO()
    if variant in ('finalize', 'readback'):
        job.workspace_job(reader, writer)
        assert calls == [mode]
        assert len(writer.getvalue().splitlines()) == 1
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            job.workspace_job(reader, writer)
        assert not calls


@pytest.mark.parametrize('variant', ['valid', 'wrong-ref', 'repeat-sequence', 'changed-packet', 'readback-first'])
def test_persistent_public_session_only_finalizes_exact_attempt(variant, monkeypatch):
    from scripts.devcontainer import managed_ssh_evidence_workspace_job as job

    ref = 'a' * 64
    packet = 'Zml4dHVyZQ=='
    started = {
        'schema': job.PUBLIC_SESSION,
        'attempt_ref': ref,
        'packet': packet,
        'proof_observed_at': '2026-12-29T11:00:00+00:00',
    }
    calls = []

    def finish(msg, *, now):
        calls.append(msg['operation'])
        return {'operation': msg['operation']}

    monkeypatch.setattr(job, 'public_finish', finish)

    def req(seq, mode):
        return {
            'schema': job.PUBLIC_REQUEST,
            'sequence': seq,
            'message': {
                **{k: started[k] for k in ('attempt_ref', 'packet', 'proof_observed_at')},
                'schema': job.PUBLIC_FINISH,
                'operation': mode,
            },
        }

    messages = [started, req(1, 'finalize'), req(2, 'finalize'), req(3, 'readback')]
    if variant == 'wrong-ref':
        messages[2]['message']['attempt_ref'] = '0' * 64
    if variant == 'repeat-sequence':
        messages[2]['sequence'] = 1
    if variant == 'changed-packet':
        messages[2]['message']['packet'] = 'b3RoZXI='
    if variant == 'readback-first':
        messages[1]['message']['operation'] = 'readback'
    reader = io.BytesIO(b''.join(canonical_statement(m) + b'\n' for m in messages))
    writer = io.BytesIO()
    if variant == 'valid':
        job.workspace_job(reader, writer)
        assert calls == ['finalize', 'finalize', 'readback']
        assert len(writer.getvalue().splitlines()) == 4
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            job.workspace_job(reader, writer)
        assert 'readback' not in calls
