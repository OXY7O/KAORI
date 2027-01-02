"""Protected browser/session readiness precedes an irreversible dispatch claim."""

from types import SimpleNamespace

import pytest

from scripts.devcontainer import native_five_key_installer_dispatch as installer


@pytest.mark.parametrize('fault', ['none', 'peer', 'factory', 'start', 'expired', 'nonce', 'dispatch'])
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
        value, nonce, channel = installer._open_private_dispatch(factory, context, live=live, claim=claim, qualify_peer=qualify_peer)
        assert value is private and nonce == 'a' * 32 and channel.channel
        assert events == ['peer', 'factory', 'start', 'live', 'host-claim']
    else:
        with pytest.raises(ValueError):
            installer._open_private_dispatch(factory, context, live=live, claim=claim, qualify_peer=qualify_peer)
        if fault != 'dispatch':
            assert 'host-claim' not in events
        if fault not in ('factory', 'peer'):
            assert events[-1] == 'close'
        if fault == 'peer':
            assert events == ['peer']
