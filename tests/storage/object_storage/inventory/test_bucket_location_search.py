from types import SimpleNamespace

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, literal
from sqlalchemy.orm import Session, registry

from app.storage.object_storage.inventory import presentation


@pytest.mark.parametrize(
    ('search', 'expected'),
    [('region-one', [2, 3]), ('not observed', [4, 5]), ('region-explicit', [1]), ('missing', [])],
)
def test_bucket_search_uses_the_displayed_location(monkeypatch, search, expected):
    engine = create_engine('sqlite://')
    metadata = MetaData()
    systems = Table('systems', metadata, Column('id', Integer, primary_key=True), Column('name', String))
    buckets = Table(
        'buckets',
        metadata,
        Column('id', Integer, primary_key=True),
        Column('object_storage_system_id', Integer),
        Column('name', String),
        Column('native_type', String),
        Column('location', String),
    )
    providers = Table('providers', metadata, Column('system_id', Integer), Column('region', String))
    metadata.create_all(engine)

    class System:
        pass

    registry().map_imperatively(System, systems)

    with Session(engine) as session:
        session.execute(systems.insert(), [{'id': i, 'name': f'System {i}'} for i in (1, 2, 3)])
        session.execute(providers.insert(), [{'system_id': 1, 'region': 'region-one'}, {'system_id': 2, 'region': ''}])
        session.execute(
            buckets.insert(),
            [
                {
                    'id': i,
                    'object_storage_system_id': system_id,
                    'name': f'Bucket {i}',
                    'native_type': 'bucket',
                    'location': location,
                }
                for i, system_id, location in [
                    (1, 1, ' region-explicit '),
                    (2, 1, '   '),
                    (3, 1, None),
                    (4, 2, ''),
                    (5, 3, None),
                ]
            ],
        )
        monkeypatch.setattr(
            presentation,
            'ObjectStorageBucket',
            SimpleNamespace(query=session.query(buckets), **dict(buckets.c.items())),
        )
        monkeypatch.setattr(presentation, 'ObjectStorageSystem', System)
        monkeypatch.setattr(presentation, 'MinioInstance', SimpleNamespace(region=providers.c.region))
        monkeypatch.setattr(presentation, '_sql_provider_label', lambda: literal('Object Storage'))
        monkeypatch.setattr(
            presentation,
            '_join_system_owner',
            lambda query: query.outerjoin(providers, providers.c.system_id == systems.c.id),
        )
        assert [row.id for row in presentation._filtered_buckets(presentation.BucketFilters(search=search))] == expected
