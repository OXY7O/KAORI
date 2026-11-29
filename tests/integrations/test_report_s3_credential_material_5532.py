"""Synthetic-only candidate payload qualification; no environment or provider read."""

from __future__ import annotations

import pytest

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    SCHEMA,
    qualify_report_s3_credential_payload,
)


def _payload():
    return {'schema': SCHEMA, 'access_key_id': 'synthetic-report-id', 'secret_access_key': 'synthetic-report-secret'}


def test_complete_pair_is_memory_only():
    payload = _payload()
    result = qualify_report_s3_credential_payload(payload)
    assert result.access_key_id == payload['access_key_id']
    assert result.secret_access_key == payload['secret_access_key']
    assert payload['access_key_id'] not in repr(result)
    assert payload['secret_access_key'] not in repr(result)


@pytest.mark.parametrize('missing', ['schema', 'access_key_id', 'secret_access_key'])
def test_missing_field_denied_even_with_legacy_environment(monkeypatch, missing):
    monkeypatch.setenv('REPORT_S3_ACCESS_KEY_ID', 'synthetic-legacy-id')
    monkeypatch.setenv('REPORT_S3_SECRET_ACCESS_KEY', 'synthetic-legacy-secret')
    payload = _payload()
    del payload[missing]
    with pytest.raises(SecretProviderError, match='Exact Report S3 credential material'):
        qualify_report_s3_credential_payload(payload)


@pytest.mark.parametrize(
    'changes',
    [
        {'schema': 'archive'},
        {'access_key_id': ''},
        {'secret_access_key': ''},
        {'access_key_id': True},
        {'secret_access_key': None},
        {'access_key_id': ' synthetic'},
        {'secret_access_key': 'synthetic\nsecret'},
        {'secret_access_key': 'synthetic secret'},
        {'access_key_id': 'a' * 257},
        {'secret_access_key': 's' * 1025},
        {'session_token': 'synthetic-extra'},
        {'archive_access_key_id': 'synthetic-other'},
    ],
)
def test_unqualified_pair_denied_without_echo(changes):
    with pytest.raises(SecretProviderError) as exc:
        qualify_report_s3_credential_payload({**_payload(), **changes})
    assert str(exc.value) == 'Exact Report S3 credential material could not be qualified.'
