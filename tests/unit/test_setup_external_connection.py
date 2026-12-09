"""Connection metadata and DBA custody serialization, no database mutation."""

from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from scripts.setup.external_connection import CA, DEFAULTS, custody_values, validate_connection

CONNECTION = dict(DEFAULTS, db_host='db.internal', ca_path='/root/postgres-ca.pem')


@pytest.mark.parametrize(
    'updates',
    [
        {'db_host': 'https://db.internal'},
        {'db_host': '999.999.1.1'},
        {'db_port': '65536'},
        {'db_port': '0'},
        {'storage_database': 'kaori'},
        {'migration_user': 'kaori_runtime'},
        {'ca_path': '../ca.pem'},
        {'password': 'unexpected'},
    ],
)
def test_invalid_connection(updates):
    with pytest.raises(ValueError):
        validate_connection(dict(CONNECTION, **updates))


def test_custody_uses_distinct_roles_and_verified_tls():
    passwords = ('runtime@secret', 'migration$secret', 'storage/secret')
    values = custody_values(CONNECTION, passwords, '123456')
    assert len(values) == 4
    for suffix, password in zip(('runtime', 'migrate', 'storage'), passwords, strict=True):
        uri = urlsplit(values[f'external-postgres-{suffix}.input'])
        assert unquote(uri.password) == password
        assert uri.hostname == 'db.internal' and uri.port == 5432
        assert parse_qs(uri.query) == {'sslmode': ['verify-full'], 'sslrootcert': [CA]}
    with pytest.raises(ValueError):
        custody_values(CONNECTION, ('same', 'same', 'different'), '123456')


@pytest.mark.parametrize('system_id', ['0', '18446744073709551616'])
def test_invalid_system_identifier(system_id):
    with pytest.raises(ValueError):
        custody_values(CONNECTION, ('one', 'two', 'three'), system_id)


def test_ipv4_endpoint():
    connection = dict(CONNECTION, db_host='192.168.10.20')
    values = custody_values(connection, ('one', 'two', 'three'), '123456')
    assert urlsplit(values['external-postgres-runtime.input']).hostname == '192.168.10.20'
