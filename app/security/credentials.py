from __future__ import annotations

import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from flask import Flask, current_app, has_app_context
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from app.security.credential_crypto import (
    CredentialEncryptionError as CredentialEncryptionError,
)
from app.security.credential_crypto import (
    _fernet_for as _fernet_for,
)
from app.security.credential_crypto import (
    normalize_keyring as normalize_keyring,
)

_PREFIX = 'enc:v1:'


_KEYRING_EXTENSION = 'kaori_integration_keyring'


def init_integration_keyring(app: Flask) -> None:
    source = app.config.get('INTEGRATION_CREDENTIAL_KEY_SOURCE', 'env')
    if source == 'env':
        return
    from app.security.integration_keyring_material import select_protected_keyring

    app.extensions[_KEYRING_EXTENSION] = select_protected_keyring(app.config)


def _configured_secrets() -> tuple[str, ...]:
    if has_app_context():
        source = current_app.config.get('INTEGRATION_CREDENTIAL_KEY_SOURCE', 'env')
        if source != 'env':
            from app.security.integration_keyring_material import IntegrationKeyring

            material = current_app.extensions.get(_KEYRING_EXTENSION)
            if source != 'protected-file' or not isinstance(material, IntegrationKeyring):
                raise CredentialEncryptionError('Integration encryption keyring is unavailable or unqualified.')
            if current_app.config.get('INTEGRATION_CREDENTIAL_KEY') not in (None, '') or current_app.config.get(
                'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS'
            ) not in (None, ''):
                raise CredentialEncryptionError('Mixed integration encryption keyring sources are not permitted.')
            return (material.current, *material.previous)
        configured = str(current_app.config.get('INTEGRATION_CREDENTIAL_KEY') or '').strip()
        previous_raw = str(current_app.config.get('INTEGRATION_CREDENTIAL_PREVIOUS_KEYS') or '')
    else:
        source = os.getenv('INTEGRATION_CREDENTIAL_KEY_SOURCE', 'env')
        if source != 'env':
            from app.security.integration_keyring_material import select_protected_keyring

            material = select_protected_keyring(os.environ)
            return (material.current, *material.previous)
        configured = (os.getenv('INTEGRATION_CREDENTIAL_KEY') or '').strip()
        previous_raw = os.getenv('INTEGRATION_CREDENTIAL_PREVIOUS_KEYS') or ''

    return normalize_keyring(configured, previous_raw)


def _fernet() -> Fernet:
    return _fernet_for(_configured_secrets()[0])


def encrypt_credential(value: str | None) -> str | None:
    if value is None or value == '':
        return value
    if value.startswith(_PREFIX):
        return value
    token = _fernet().encrypt(value.encode('utf-8')).decode('ascii')
    return f'{_PREFIX}{token}'


def decrypt_credential(value: str | None) -> str | None:
    if value is None or value == '':
        return value
    if not value.startswith(_PREFIX):
        raise CredentialEncryptionError(
            'Stored integration credential is not encrypted with the canonical enc:v1 format. '
            'Run the integration-domain migration or restore a valid database backup.'
        )
    token = value[len(_PREFIX) :]
    last_error: InvalidToken | None = None
    for secret in _configured_secrets():
        try:
            return _fernet_for(secret).decrypt(token.encode('ascii')).decode('utf-8')
        except InvalidToken as exc:
            last_error = exc
    raise CredentialEncryptionError(
        'Integration credential cannot be decrypted with the configured current or previous keys.'
    ) from last_error


class EncryptedText(TypeDecorator[str]):
    """Transparent encrypted-at-rest text for integration credentials."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Any) -> str | None:
        return encrypt_credential(value)

    def process_result_value(self, value: str | None, dialect: Any) -> str | None:
        return decrypt_credential(value)
