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
