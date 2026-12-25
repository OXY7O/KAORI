"""The provider signing adapter keeps tokens in memory and always retires them."""

from types import SimpleNamespace

import pytest


@pytest.mark.parametrize('outcome', ['success', 'requalify-refused', 'adapter-refused', 'after-refused'])
def test_native_proof_workspace_retires_pair_for_every_outcome(monkeypatch, outcome):
    from scripts import ssh_evidence_workspace as workspace

    calls = []
    selection = SimpleNamespace(
        native=SimpleNamespace(selector='exact', deployment='receipt', path='fixture'),
        issued_at='issued',
        expires_at='expires',
    )

    def qualify():
        calls.append('qualify')
        if outcome == 'requalify-refused' or (outcome == 'after-refused' and calls.count('qualify') == 2):
            raise ValueError('fixture refusal')
        return selection

    def adapter(*args, **kwargs):
        calls.append('sign')
        assert args == ('exact',)
        assert kwargs['token'] == 'sign-token' and kwargs['inspection_token'] == 'inspect-token'
        if outcome == 'adapter-refused':
            raise ValueError('fixture refusal')
        return b'public-proof'

    monkeypatch.setattr(workspace, '_prepare_with_openbao_transit', adapter)
    monkeypatch.setattr(workspace, 'retire_pair', lambda transport, tokens: calls.append(('retired', tokens)))
    tokens = ('sign-token', 'inspect-token')
    if outcome == 'success':
        assert workspace.prepare_native_proof(qualify, tokens, transport=object()) == b'public-proof'
    else:
        with pytest.raises(ValueError):
            workspace.prepare_native_proof(qualify, tokens, transport=object())
    assert ('retired', tokens) in calls
    if outcome == 'requalify-refused':
        assert 'sign' not in calls


def test_rebind_validates_old_attestation_without_signing_or_changing_deadline(monkeypatch):
    import base64
    import json
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from scripts import ssh_evidence_workspace as workspace
    from scripts.devcontainer.credential_evidence_intake import PublicationSelection

    now = datetime.now(UTC)
    old = PublicationSelection(SimpleNamespace(selector='same-selector', deployment='same-deployment'),
                               now - timedelta(minutes=10), now + timedelta(minutes=20), 'a' * 64, 'b' * 64, 'c' * 64)
    fresh = replace(old, cohort_ref='d' * 64, issued_at=now, expires_at=now + timedelta(minutes=60))
    payload = b'public-fixture-payload'
    packet = {
        'bundle': base64.b64encode(b'{"connection_id":2}').decode(),
        'cluster': 'fixture-cluster',
        'record': '11111111-2222-4333-8444-555555555555',
        'created': now.isoformat(),
        'payload': base64.b64encode(payload).decode(),
        'signature': 'f' * 128,
    }
    monkeypatch.setattr(workspace.db.session, 'rollback', lambda: None)
    monkeypatch.setattr(workspace, 'validate_intake', lambda *args, **kwargs: old)
    monkeypatch.setattr(workspace, 'historical_draft_rows', lambda **kwargs: 'historical-six')
    monkeypatch.setattr(workspace, '_current_draft_rows', lambda **kwargs: (None, 'current-six'))
    monkeypatch.setattr(workspace, 'qualify_current_publication_selection', lambda **kwargs: fresh)
    monkeypatch.setattr(workspace, 'qualify_equivalent_replacement', lambda original, prior, new, **kwargs: fresh.cohort_ref)
    rebound = replace(old, cohort_ref=fresh.cohort_ref)
    def serialize(connection, selection):
        assert connection == 2 and selection == rebound
        return b'rebound-intake-only'
    monkeypatch.setattr(workspace, 'serialize_intake', serialize)
    monkeypatch.setattr(workspace, 'current_selection', lambda connection: fresh)
    monkeypatch.setattr(workspace, 'requalify_intake', lambda *args, **kwargs: rebound)
    def finalize(selector, **kwargs):
        assert selector == old.native.selector and kwargs['deployment'] == old.native.deployment
        assert kwargs['payload'] == payload and kwargs['independent_signature'] == bytes.fromhex(packet['signature'])
        assert kwargs['issued_at'] == old.issued_at and kwargs['expires_at'] == old.expires_at
        return ('public-evidence', b'verified-fixture')
    monkeypatch.setattr(workspace, 'finalize_openbao_credential_evidence', finalize)
    def forbidden(*args, **kwargs):
        pytest.fail('rebind must never call provider or retirement')
    monkeypatch.setattr(workspace, 'fixed_transport', forbidden)
    result = json.loads(workspace.operation('rebind', 2, packet))
    assert result == packet | {'bundle': base64.b64encode(b'rebound-intake-only').decode()}
    monkeypatch.setattr(workspace, 'finalize_openbao_credential_evidence', lambda *args, **kwargs: None)
    with pytest.raises(ValueError):
        workspace.operation('rebind', 2, packet)
