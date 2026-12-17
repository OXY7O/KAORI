from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine
from sqlalchemy.orm import Session

from app.kubernetes.tenant import registry_context


@pytest.mark.parametrize(
    ('search', 'expected'),
    [(' PLATFORM ', [1, 2]), ('%', [3]), ('_', [1]), ('97', [3]), ('absent', [])],
)
def test_tenant_registry_search_matches_literal_names_and_slugs(monkeypatch, search, expected):
    engine = create_engine('sqlite://')
    metadata = MetaData()
    tenants = Table(
        'tenants',
        metadata,
        Column('id', Integer, primary_key=True),
        Column('name', String),
        Column('slug', String),
        Column('created_at', Integer),
    )
    metadata.create_all(engine)
    cluster_query = Mock()
    cluster_query.order_by.return_value.all.return_value = []
    monkeypatch.setattr(registry_context, 'Cluster', SimpleNamespace(query=cluster_query, name=tenants.c.name))

    with Session(engine) as session:
        session.execute(
            tenants.insert(),
            [
                {'id': 1, 'name': 'Platform_ops', 'slug': 'ops-west', 'created_at': 10},
                {'id': 2, 'name': 'Platform East', 'slug': 'ops-east', 'created_at': 9},
                {'id': 3, 'name': 'Budget 5%', 'slug': 'budget-97', 'created_at': 8},
            ],
        )
        monkeypatch.setattr(
            registry_context,
            'Tenant',
            SimpleNamespace(query=session.query(tenants), **dict(tenants.c.items())),
        )
        matches = []

        def inspect_page_query(query, *, page, per_page):
            matches.extend(row.id for row in query.limit(per_page).offset((page - 1) * per_page))
            # This fixture isolates the paginated search from later enrichment queries.
            return [], {}

        monkeypatch.setattr(registry_context, 'paginate_query', inspect_page_query)
        registry_context.get_tenant_registry_context(search=search, include_decommission_preflight=False)
        assert matches == expected
    engine.dispose()
