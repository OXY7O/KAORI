"""Synthetic compatibility of the existing enc:v1 key history (#5615)."""

import pytest
from flask import Flask

from app.security import credentials
from app.security.integration_keyring_material import (
    SCHEMA,
    qualify_keyring_payload,
    require_legacy_equivalence,
)

_CURRENT = 'synthetic-current-key'
_PREVIOUS = ('synthetic-previous-one', 'synthetic-previous-two')


def _payload() -> dict[str, object]:
    return {'schema': SCHEMA, 'current': _CURRENT, 'previous': list(_PREVIOUS)}


def test_effective_legacy_order_and_redaction() -> None:
    material = qualify_keyring_payload(_payload())
    require_legacy_equivalence(
        material, current=f' {_CURRENT} ', previous_raw=f' {_PREVIOUS[0]},,{_CURRENT},{_PREVIOUS[1]},{_PREVIOUS[0]}'
    )
    assert 'synthetic' not in repr(material)
    assert credentials.normalize_keyring(_CURRENT, ','.join(_PREVIOUS)) == (_CURRENT, *_PREVIOUS)


@pytest.mark.parametrize('previous', [[], [_PREVIOUS[0]], list(reversed(_PREVIOUS)), ['other', _PREVIOUS[1]]])
def test_missing_reordered_or_changed_history_denied(previous: list[str]) -> None:
    material = qualify_keyring_payload({**_payload(), 'previous': previous})
    with pytest.raises(credentials.CredentialEncryptionError, match='unqualified'):
        require_legacy_equivalence(material, current=_CURRENT, previous_raw=','.join(_PREVIOUS))


@pytest.mark.parametrize(
    'change',
    [
        {'schema': 'wrong'},
        {'current': ''},
        {'current': ' outer '},
        {'current': None},
        {'previous': None},
        {'previous': 'not-list'},
        {'previous': [_CURRENT]},
        {'previous': [_PREVIOUS[0], _PREVIOUS[0]]},
        {'previous': ['contains,separator']},
        {'previous': ['invalid\nkey']},
        {'previous': ['x' * 4097]},
        {'previous': ['x'] * 65},
        {'extra': 'unexpected'},
    ],
)
def test_invalid_keyring_denied(change: dict[str, object]) -> None:
    with pytest.raises(credentials.CredentialEncryptionError, match='unqualified'):
        qualify_keyring_payload({**_payload(), **change})


def test_missing_history_field_denied() -> None:
    with pytest.raises(credentials.CredentialEncryptionError):
        qualify_keyring_payload({'schema': SCHEMA, 'current': _CURRENT})


@pytest.mark.parametrize('app_context', [False, True])
def test_legacy_ciphertext_compatible_in_both_contexts(
    monkeypatch: pytest.MonkeyPatch, app_context: bool
) -> None:
    # Create fixtures with the existing implementation and each historic key.
    ciphertexts = []
    for key in (_CURRENT, *_PREVIOUS):
        monkeypatch.setenv('INTEGRATION_CREDENTIAL_KEY', key)
        monkeypatch.setenv('INTEGRATION_CREDENTIAL_PREVIOUS_KEYS', '')
        ciphertexts.append(credentials.encrypt_credential('synthetic-plaintext'))

    material = qualify_keyring_payload(_payload())
    require_legacy_equivalence(material, current=_CURRENT, previous_raw=','.join(_PREVIOUS))

    def verify() -> None:
        for ciphertext in ciphertexts:
            assert credentials.decrypt_credential(ciphertext) == 'synthetic-plaintext'
        new = credentials.encrypt_credential('synthetic-new')
        assert new is not None and new.startswith('enc:v1:')
        assert credentials._fernet_for(_CURRENT).decrypt(new[len('enc:v1:') :].encode()) == b'synthetic-new'

    if app_context:
        monkeypatch.setenv('INTEGRATION_CREDENTIAL_KEY', 'unrelated-env-key')
        app = Flask(__name__)
        app.config.update(
            INTEGRATION_CREDENTIAL_KEY=material.current,
            INTEGRATION_CREDENTIAL_PREVIOUS_KEYS=','.join(material.previous),
        )
        with app.app_context():
            verify()
    else:
        monkeypatch.setenv('INTEGRATION_CREDENTIAL_KEY', material.current)
        monkeypatch.setenv('INTEGRATION_CREDENTIAL_PREVIOUS_KEYS', ','.join(material.previous))
        verify()
