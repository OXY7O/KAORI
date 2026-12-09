"""Database ciphertext compatibility across keyring delivery and recovery (#5615)."""

import json
import shutil
from pathlib import Path

import pytest
import sqlalchemy as sa
from cryptography.fernet import Fernet, InvalidToken

from app.security.credentials import CredentialEncryptionError, EncryptedText
from app.security.integration_keyring_material import SCHEMA

_CURRENT = Fernet.generate_key().decode('ascii')
_PREVIOUS = ('synthetic-previous-one', 'synthetic-previous-two')


def _env_key(monkeypatch, current):
    monkeypatch.setenv('INTEGRATION_CREDENTIAL_KEY_SOURCE', 'env')
    monkeypatch.setenv('INTEGRATION_CREDENTIAL_KEY', current)
    monkeypatch.delenv('INTEGRATION_CREDENTIAL_PREVIOUS_KEYS', raising=False)


def _protected_keyring(monkeypatch, path: Path, previous=_PREVIOUS):
    path.write_text(
        json.dumps(
            {
                'version': 1,
                'material': {'schema': SCHEMA, 'current': _CURRENT, 'previous': list(previous)},
            }
        ),
        encoding='utf-8',
    )
    path.chmod(0o600)
    monkeypatch.delenv('INTEGRATION_CREDENTIAL_KEY', raising=False)
    monkeypatch.delenv('INTEGRATION_CREDENTIAL_PREVIOUS_KEYS', raising=False)
    monkeypatch.setenv('INTEGRATION_CREDENTIAL_KEY_SOURCE', 'protected-file')
    monkeypatch.setenv('INTEGRATION_OPENBAO_VERSION', '1')
    monkeypatch.setenv('INTEGRATION_KEYRING_FILE', str(path))


@pytest.fixture
def recovered_database(tmp_path, monkeypatch):
    source = tmp_path / 'original.sqlite'
    table = sa.Table(
        'credentials',
        sa.MetaData(),
        sa.Column('id', sa.Integer, primary_key=True),
        sa.Column('secret', EncryptedText(), nullable=False),
    )
    engine = sa.create_engine(f'sqlite+pysqlite:///{source}')
    table.metadata.create_all(engine)
    with engine.begin() as connection:
        for index, key in enumerate((_CURRENT, *_PREVIOUS), start=1):
            _env_key(monkeypatch, key)
            connection.execute(table.insert().values(id=index, secret=f'synthetic-value-{index}'))
    engine.dispose()
    restored = tmp_path / 'restored.sqlite'
    shutil.copyfile(source, restored)
    engine = sa.create_engine(f'sqlite+pysqlite:///{restored}')
    _protected_keyring(monkeypatch, tmp_path / 'keyring.json')
    try:
        yield engine, table
    finally:
        engine.dispose()


def test_recovered_ciphertext_reads_with_current_and_previous_keys(recovered_database):
    engine, table = recovered_database
    with engine.begin() as connection:
        raw = connection.execute(sa.text('SELECT secret FROM credentials ORDER BY id')).scalars().all()
        assert all(value.startswith('enc:v1:') and 'synthetic-value' not in value for value in raw)
        assert connection.execute(sa.select(table.c.secret).order_by(table.c.id)).scalars().all() == [
            'synthetic-value-1',
            'synthetic-value-2',
            'synthetic-value-3',
        ]
        connection.execute(table.insert().values(id=4, secret='synthetic-new'))
        token = connection.execute(sa.text('SELECT secret FROM credentials WHERE id=4')).scalar_one()
        assert Fernet(_CURRENT.encode()).decrypt(token.removeprefix('enc:v1:').encode()) == b'synthetic-new'
        with pytest.raises(InvalidToken):
            Fernet(Fernet.generate_key()).decrypt(token.removeprefix('enc:v1:').encode())


@pytest.mark.parametrize('missing', [0, 1])
def test_missing_previous_key_denies_historical_read(recovered_database, tmp_path, monkeypatch, missing):
    engine, table = recovered_database
    _protected_keyring(monkeypatch, tmp_path / 'keyring.json', previous=(_PREVIOUS[1 - missing],))
    with engine.connect() as connection:
        assert connection.execute(sa.select(table.c.secret).where(table.c.id == 1)).scalar_one() == 'synthetic-value-1'
        with pytest.raises(CredentialEncryptionError, match='cannot be decrypted'):
            connection.execute(sa.select(table.c.secret).where(table.c.id == missing + 2)).scalar_one()


@pytest.mark.parametrize('change', ['version', 'mixed-env', 'mode', 'missing-file'])
def test_unqualified_recovery_delivery_denies_read(recovered_database, tmp_path, monkeypatch, change):
    engine, table = recovered_database
    path = tmp_path / 'keyring.json'
    if change == 'version':
        monkeypatch.setenv('INTEGRATION_OPENBAO_VERSION', '2')
    elif change == 'mixed-env':
        monkeypatch.setenv('INTEGRATION_CREDENTIAL_KEY', _CURRENT)
    elif change == 'mode':
        path.chmod(0o644)
    else:
        path.unlink()
    with engine.connect() as connection, pytest.raises(CredentialEncryptionError, match='unqualified'):
        connection.execute(sa.select(table.c.secret).where(table.c.id == 1)).scalar_one()
