"""Static credential schema and destructive downgrade boundaries (#5611, #5532, #5609)."""

import importlib
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_REVISIONS = (
    '20261201_idp_service_credential',
    '20261201_report_storage_candidate',
    '20261201_archive_s3_candidate',
    '20261201_storage_revisions',
)


@pytest.fixture
def schema(monkeypatch):
    engine = sa.create_engine('sqlite+pysqlite:///:memory:')
    with engine.begin() as connection:
        connection.execute(
            sa.text('CREATE TABLE identity_providers (id INTEGER PRIMARY KEY, configuration_json JSON NOT NULL)')
        )
        connection.execute(sa.text("INSERT INTO identity_providers VALUES (1, '{}')"))
        operations = Operations(MigrationContext.configure(connection))
        modules = [importlib.import_module(f'migrations.versions.{name}') for name in _REVISIONS]
        for module in modules:
            monkeypatch.setattr(module, 'op', operations)
            module.upgrade()
        yield connection, modules
    engine.dispose()


def _insert_candidate(connection, domain, row_id=1, revision='a' * 32, proof=None):
    table = sa.Table(f'{domain}_storage_candidates', sa.MetaData(), autoload_with=connection)
    values = dict(
        id=row_id,
        revision=revision,
        endpoint_url='https://s3.example.invalid',
        bucket=domain,
        region='us-east-1',
        prefix=domain,
        force_path_style=True,
        access_key_id='enc:v1:fixture-a',
        secret_access_key='enc:v1:fixture-b',
        updated_at=datetime.now(UTC),
    )
    if 'verified_target_digest' in table.c:
        values['verified_target_digest'] = proof
    connection.execute(table.insert().values(**values))


def test_empty_upgrade_downgrade_preserves_legacy_identity(schema):
    connection, modules = schema
    assert connection.execute(sa.text('SELECT service_credential FROM identity_providers')).scalar_one() is None
    for module in reversed(modules):
        module.downgrade()
    assert sa.inspect(connection).get_table_names() == ['identity_providers']
    assert connection.execute(sa.text('SELECT id, configuration_json FROM identity_providers')).one() == (1, '{}')


@pytest.mark.parametrize('marker,secret', [('database', None), (None, 'enc:v1:fixture')])
def test_identity_downgrade_rejects_owned_material(schema, marker, secret):
    connection, modules = schema
    table = sa.Table('identity_providers', sa.MetaData(), autoload_with=connection)
    connection.execute(
        table.update().values(configuration_json={'credential_source': marker}, service_credential=secret)
    )
    with pytest.raises(RuntimeError, match='explicit recovery migration'):
        modules[0].downgrade()
    assert 'service_credential' in {
        column['name'] for column in sa.inspect(connection).get_columns('identity_providers')
    }


@pytest.mark.parametrize('domain', ['report', 'archive'])
def test_revision_upgrade_allows_multiple_unique_generations(schema, domain):
    connection, _ = schema
    _insert_candidate(connection, domain)
    _insert_candidate(connection, domain, row_id=2, revision='b' * 32)
    with pytest.raises(sa.exc.IntegrityError), connection.begin_nested():
        _insert_candidate(connection, domain, row_id=3)
    table = sa.Table(f'{domain}_storage_candidates', sa.MetaData(), autoload_with=connection)
    assert connection.execute(sa.select(sa.func.count()).select_from(table)).scalar_one() == 2


@pytest.mark.parametrize('domain', ['report', 'archive'])
@pytest.mark.parametrize('row_id,proof', [(2, None), (1, 'f' * 64)])
def test_revision_downgrade_denies_history_before_mutating_either_table(schema, domain, row_id, proof):
    connection, modules = schema
    _insert_candidate(connection, domain, row_id=row_id, proof=proof)
    with pytest.raises(RuntimeError, match='explicit recovery migration'):
        modules[-1].downgrade()
    for name in ('report', 'archive'):
        assert 'verified_target_digest' in {
            column['name'] for column in sa.inspect(connection).get_columns(f'{name}_storage_candidates')
        }


@pytest.mark.parametrize('domain,index', [('report', 1), ('archive', 2)])
def test_candidate_downgrade_denies_populated_table(schema, domain, index):
    connection, modules = schema
    _insert_candidate(connection, domain)
    modules[-1].downgrade()
    with pytest.raises(RuntimeError, match='approved recovery migration'):
        modules[index].downgrade()
    assert sa.inspect(connection).has_table(f'{domain}_storage_candidates')
