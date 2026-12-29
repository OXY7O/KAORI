"""Private producer process never receives database credentials or private keys."""

import base64
import io
import json
from types import SimpleNamespace

import pytest

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer import managed_ssh_evidence_protocol as protocol
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.mark.parametrize('failure', ['none', 'wrong-challenge', 'wrong-parent', 'bad-ref', 'extra', 'early-end'])
def test_producer_accepts_only_matching_private_responses(failure, monkeypatch):
    from scripts.devcontainer import managed_ssh_evidence_producer_job as job

    value, now = selection()
    ref = 'a' * 64
    packet = SimpleNamespace(
        selection=value,
        attempt=SimpleNamespace(evidence_ref=ref),
        project=PROJECT,
        connection_id=2,
        source='b' * 40,
        image='sha256:' + 'c' * 64,
        identity_pins=('d' * 64, 'e' * 64),
        nonce='f' * 64,
        raw_attempt=b'synthetic',
        raw_install=b'synthetic',
        pin=b'synthetic',
        bundle=b'synthetic',
    )
    writer = io.BytesIO()

    class Reader:
        seq = 0

        def readline(self, limit):
            self.seq += 1
            if self.seq == 1:
                return (
                    canonical_statement(
                        dict(
                            schema=protocol.START,
                            attempt_ref=('0' * 64 if failure == 'bad-ref' else ref),
                            packet=base64.b64encode(b'private packet').decode(),
                        )
                    )
                    + b'\n'
                )
            msg = json.loads(writer.getvalue().splitlines()[-1])
            if failure == 'early-end':
                return b''
            ack = {k: msg[k] for k in ('attempt_ref', 'sequence', 'challenge', 'operation')}
            ack['schema'] = protocol.RESPONSE
            if msg['operation'] == 'login':
                ack.update(
                    purpose=msg['purpose'] if failure != 'wrong-parent' else 'other', parent=msg['purpose'] + '-parent'
                )
            if failure == 'wrong-challenge':
                ack['challenge'] = '0' * 32
            if failure == 'extra':
                ack['key'] = 'not permitted'
            return canonical_statement(ack) + b'\n'

    monkeypatch.setattr(job, 'verify_packet', lambda *a, **k: packet)
    output = canonical_statement(
        dict(
            schema='kaori.secrets.typed_credential_evidence.v1',
            state='active',
            deployment_evidence_ref='b' * 64,
            issuer_evidence_ref='c' * 64,
            key_sha256='d' * 64,
            statement_sha256='e' * 64,
            issuer_signature='f' * 128,
            source_owner_id=1,
            checker_id=2,
            issued_at='2026-12-29T10:00:00+00:00',
            expires_at='2026-12-29T11:00:00+00:00',
        )
    )

    class Transport:
        def __init__(self, **kw):
            pass

    def prepare(**kwargs):
        assert kwargs['isolated_currentness'] is True
        assert kwargs['qualify']() == value
        assert kwargs['reservation_current'](ref)
        for role in ('sign', 'inspect'):
            assert kwargs['login'](SimpleNamespace(purpose=role)) == role + '-parent'
        return output

    monkeypatch.setattr(job, 'KV2HTTPTransport', Transport)
    monkeypatch.setattr(job, '_prepare_managed_proof', prepare)
    if failure == 'none':
        job.producer_job(Reader(), writer)
        last = json.loads(writer.getvalue().splitlines()[-1])
        assert last['schema'] == protocol.RESULT and base64.b64decode(last['payload']) == output
        assert b'sign-parent' not in writer.getvalue() and b'inspect-parent' not in writer.getvalue()
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            job.producer_job(Reader(), writer)
