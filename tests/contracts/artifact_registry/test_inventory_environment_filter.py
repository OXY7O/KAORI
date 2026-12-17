import pytest
from sqlalchemy import Column, Integer, String, create_engine
from sqlalchemy.orm import Session, declarative_base

from app.artifact_registry import presentation_inventory

_Base = declarative_base()


class _RegistrySource(_Base):
    __tablename__ = 'registry_source'
    id = Column(Integer, primary_key=True)
    environment = Column(String)


@pytest.mark.parametrize(
    ('environment', 'expected_ids'),
    [
        ('Not Set', [1, 2]),
        ('production', [3]),
        ('', [1, 2, 3]),
    ],
)
def test_inventory_environment_filter_matches_displayed_source_environment(monkeypatch, environment, expected_ids):
    monkeypatch.setattr(presentation_inventory, 'IntegrationInstance', _RegistrySource)
    engine = create_engine('sqlite://')
    _Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(
            [
                _RegistrySource(id=1, environment=None),
                _RegistrySource(id=2, environment=''),
                _RegistrySource(id=3, environment='Production'),
            ]
        )
        session.commit()
        query = presentation_inventory._inventory_scope_filter(
            session.query(_RegistrySource),
            resource='artifacts',
            source_id=None,
            environment=environment,
            visibility='',
        )

        assert [row.id for row in query.order_by(_RegistrySource.id).all()] == expected_ids
