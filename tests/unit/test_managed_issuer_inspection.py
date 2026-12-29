"""Managed native metadata is read-only, actor-purpose-specific and exact-bound."""

import base64
from dataclasses import replace
from hashlib import sha256

import pytest

from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError


@pytest.mark.parametrize('purpose', ['owner', 'checker'])
@pytest.mark.parametrize(
    'fault',
    [None, 'wrong-policy', 'wrong-auth', 'wrong-cluster', 'expired', 'unsafe-key', 'wrong-binding', 'unavailable'],
)
def test_managed_inspection_returns_only_pinned_public_metadata(monkeypatch, purpose, fault):
    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_issuer_inspection as adapter

    monkeypatch.setenv('APP_ENV', 'development')
    cluster = '12345678-1234-4234-9234-123456789abc'
    raw = b'x' * 32
    binding = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        cluster,
        '',
        'kaori-x300-issuer',
        'kubespray-issuer',
        1,
        sha256(raw).hexdigest(),
    )
    if fault == 'wrong-binding':
        binding = replace(binding, key_name='other')
    health = {
        'initialized': True,
        'sealed': False,
        'standby': False,
        'version': '2.7.3',
        'cluster_id': cluster if fault != 'wrong-cluster' else 'different',
    }
    token = {
        'policies': [f'kaori-issuer-{purpose}-native' if fault != 'wrong-policy' else 'root'],
        'identity_policies': [],
        'path': f'auth/kaori-issuer-{purpose}-cert/login' if fault != 'wrong-auth' else 'auth/token/create',
        'type': 'service',
        'renewable': True,
        'creation_ttl': 300,
        'explicit_max_ttl': 900,
        'ttl': 0 if fault == 'expired' else 20,
    }
    metadata = {
        'name': 'kubespray-issuer',
        'type': 'ed25519',
        'supports_signing': True,
        'derived': False,
        'exportable': fault == 'unsafe-key',
        'allow_plaintext_backup': False,
        'deletion_allowed': False,
        'imported_key': False,
        'auto_rotate_period': 0,
        'latest_version': 1,
        'min_decryption_version': 1,
        'min_encryption_version': 0,
        'keys': {'1': {'public_key': base64.b64encode(raw).decode()}},
    }
    seen = []

    def read(session, selected, path):
        assert session.trust_env is False
        seen.append((selected, path))
        if fault == 'unavailable':
            raise SecretProviderError('fixture unavailable')
        return {
            'sys/health': health,
            'auth/token/lookup-self': {'data': token},
            'kaori-x300-issuer/keys/kubespray-issuer': {'data': metadata},
        }[path]

    monkeypatch.setattr(adapter, '_read', read)
    if fault is None:
        result = adapter.observe_managed_issuer(binding, purpose=purpose)
        assert result.binding == binding and result.public_key_hex == raw.hex()
        assert seen == [
            (purpose, path)
            for path in (
                'sys/health',
                'auth/token/lookup-self',
                'kaori-x300-issuer/keys/kubespray-issuer',
                'auth/token/lookup-self',
                'sys/health',
            )
        ]
    else:
        with pytest.raises(SecretProviderError):
            adapter.observe_managed_issuer(binding, purpose=purpose)
        if fault == 'wrong-binding':
            assert not seen
