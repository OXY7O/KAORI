"""Native checkpoint source invariants; real Proxy qualification is separate."""
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint as checkpoint
from scripts.devcontainer.provision_native_startup import _startup_read_scopes


def test_checkpoint_cannot_accept_arbitrary_scope(monkeypatch):
    session = Mock()
    monkeypatch.setattr(checkpoint.requests, 'Session', session)
    scopes = _startup_read_scopes(server=False)
    scopes['flask-signing'] = ('sys/policies/acl/root', lambda x: x)
    with pytest.raises(ValueError):
        checkpoint.compare_material('12345678-1234-4234-9234-123456789abc', scopes,
                                    dict.fromkeys(scopes, 1), dict.fromkeys(scopes, None))
    session.assert_not_called()
