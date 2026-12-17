from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import Column, DateTime, Integer, String, create_engine
from sqlalchemy.orm import Session, declarative_base

from app.platform_operations.jobs import presentation

_Base = declarative_base()


class _Execution(_Base):
    __tablename__ = 'job_execution'
    id = Column(Integer, primary_key=True)
    status = Column(String, nullable=False)
    queue_name = Column(String, nullable=False)
    workload_class = Column(String, nullable=False)
    updated_at = Column(DateTime(timezone=True))
    completed_at = Column(DateTime(timezone=True))


@pytest.mark.parametrize(
    ('registered', 'recorded', 'expected'),
    [
        ((), (), set()),
        (('inventory', 'inventory'), (), {'inventory'}),
        ((), ('legacy', 'legacy'), {'legacy'}),
        (('inventory', 'validation'), ('inventory', 'legacy', 'legacy'), {'inventory', 'validation', 'legacy'}),
    ],
)
def test_queue_summary_matches_registered_and_historical_queue_rows(monkeypatch, registered, recorded, expected):
    engine = create_engine('sqlite://')
    _Base.metadata.create_all(engine)
    now = datetime.now(UTC)

    def unexpected_broker_inspection():
        pytest.fail('The overview status poll must not inspect the broker.')

    with Session(engine) as session:
        session.add_all(
            _Execution(
                status='succeeded',
                queue_name=queue,
                workload_class='standard',
                updated_at=now,
                completed_at=now,
            )
            for queue in recorded
        )
        session.commit()
        monkeypatch.setattr(presentation, 'JobExecution', _Execution)
        monkeypatch.setattr(presentation, 'db', SimpleNamespace(session=session))
        monkeypatch.setattr(
            presentation, 'list_job_definitions', lambda: tuple(SimpleNamespace(queue_name=q) for q in registered)
        )
        monkeypatch.setattr(presentation, 'present_user_datetime', lambda value, empty=None: str(value or empty))
        monkeypatch.setattr(presentation, 'inspect_celery_topology', unexpected_broker_inspection)

        counters = presentation.build_job_execution_status_context()['job_stats']
        assert counters['queues'] == len(expected)
        assert counters['active'] == 0
        assert counters['total'] == len(recorded)

        monkeypatch.setattr(presentation, 'inspect_celery_topology', lambda: None)
        monkeypatch.setattr(presentation, 'get_queue_readiness', lambda queue, **kwargs: {'tone': 'unknown'})
        rows = presentation.build_job_execution_context(tab='queues')['job_queue_rows']
        assert {row['name'] for row in rows} == expected
