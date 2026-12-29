"""Bounded private host/producer exchange, all handles synthetic."""

import base64
import io

import pytest

from app.common.credential_version_proof import canonical_statement


@pytest.mark.parametrize(
    'failure',
    [
        'none',
        'repeat',
        'wrong-order',
        'wrong-attempt',
        'drift',
        'lost-response',
        'extra',
        'cleanup',
        'result-before-both',
    ],
)
def test_protocol_retires_all_known_parents(failure):
    from scripts.devcontainer import managed_ssh_evidence_protocol as protocol

    ref = 'a' * 64

    def req(seq, kind, **extra):
        return dict(
            schema=protocol.REQUEST, attempt_ref=ref, sequence=seq, challenge=f'{seq:032x}', operation=kind, **extra
        )

    payload = canonical_statement(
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
    messages = [
        req(1, 'current'),
        req(2, 'login', purpose='sign'),
        req(3, 'current'),
        req(4, 'login', purpose='inspect'),
        dict(schema=protocol.RESULT, attempt_ref=ref, sequence=5, payload=base64.b64encode(payload).decode()),
    ]
    if failure == 'repeat':
        messages[3] = req(4, 'login', purpose='sign')
    if failure == 'wrong-order':
        messages[1] = req(2, 'login', purpose='inspect')
    if failure == 'wrong-attempt':
        messages[2]['attempt_ref'] = '0' * 64
    if failure == 'extra':
        messages[-1]['token'] = 'not output'
    if failure == 'lost-response':
        messages.pop()
    if failure == 'result-before-both':
        messages.pop(3)
        messages[-1]['sequence'] = 4
    reader = io.BytesIO(b''.join(canonical_statement(m) + b'\n' for m in messages))
    writer = io.BytesIO()
    parents = []
    retired = []

    def current():
        return failure != 'drift' or len(parents) == 0

    def acquire(role):
        parents.append((role, role + '-parent'))
        return parents[-1][1]

    def retire(role, token):
        retired.append((role, token))
        if failure == 'cleanup' and role == 'inspect':
            raise RuntimeError('fixture retirement failure')

    kwargs = dict(
        expected_ref=ref, packet=b'synthetic private packet', read_current=current, acquire=acquire, retire=retire
    )
    if failure == 'none':
        assert protocol.drive_exchange(reader, writer, **kwargs) == payload
        assert len(parents) == 2
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            protocol.drive_exchange(reader, writer, **kwargs)
    assert sorted(retired) == sorted(parents)
    assert b'synthetic private packet' not in writer.getvalue()  # encoded
