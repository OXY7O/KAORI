"""Protected browser/session readiness precedes an irreversible dispatch claim."""

from types import SimpleNamespace

import pytest

from scripts.devcontainer import native_five_key_installer_dispatch as installer


@pytest.mark.parametrize('fault', ['none', 'peer', 'budget-before-ui', 'factory', 'start', 'expired', 'budget-after-ui', 'nonce', 'dispatch'])
def test_private_ui_preflight_before_host_dispatch_claim(monkeypatch, fault):
    context = {'project': 'fixture'}
    events = []
    # The protected input implementation has separately qualified real socket
    # and TLS fixtures. Here the side-effect boundaries are instrumented to
    # assert order and cleanup in the host coordinator.
    private = object.__new__(installer.FiveKeyProtectedInputs)

    def qualify_peer():
        events.append('peer')
        if fault == 'peer':
            raise ValueError('peer namespace unavailable')

    def require_budget():
        events.append('budget')
        if fault == 'budget-before-ui' or (fault == 'budget-after-ui' and 'start' in events):
            raise ValueError('not enough remaining time')

    def factory(row):
        assert row == context
        events.append('factory')
        if fault == 'factory':
            raise ValueError('missing enrolled custody')
        return private

    def start(self, row, *, live):
        assert row == context and self is private
        events.append('start')
        if fault == 'start':
            raise ValueError('browser trust refused')
        return 'wrong' if fault == 'nonce' else 'a' * 32

    def live():
        events.append('live')
        if fault == 'expired':
            raise ValueError('approval expired')

    def close(self):
        assert self is private
        events.append('close')

    def claim(value):
        assert value is private
        events.append('host-claim')
        if fault == 'dispatch':
            raise ValueError('host claim refused')
        return SimpleNamespace(channel=True)

    monkeypatch.setattr(installer.FiveKeyProtectedInputs, 'start', start)
    monkeypatch.setattr(installer.FiveKeyProtectedInputs, 'close', close)

    if fault == 'none':
        value, nonce, channel = installer._open_private_dispatch(factory, context, live=live, claim=claim, qualify_peer=qualify_peer, require_budget=require_budget)
        assert value is private and nonce == 'a' * 32 and channel.channel
        assert events == ['peer', 'budget', 'factory', 'start', 'live', 'budget', 'host-claim']
    else:
        with pytest.raises(ValueError):
            installer._open_private_dispatch(factory, context, live=live, claim=claim, qualify_peer=qualify_peer, require_budget=require_budget)
        if fault != 'dispatch':
            assert 'host-claim' not in events
        if fault not in ('factory', 'peer', 'budget-before-ui'):
            assert events[-1] == 'close'
        if fault == 'peer':
            assert events == ['peer']
        if fault == 'budget-before-ui':
            assert events == ['peer', 'budget']
