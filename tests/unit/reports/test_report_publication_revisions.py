"""Publication revisions preserve earlier artifact references and lifecycle."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.models.report import Report
from app.reports import revisions


@pytest.fixture
def source_report(monkeypatch):
    source = SimpleNamespace(
        id=11,
        revision_series=None,
        revision_number=1,
        status='ready',
        file_path='s3:reports/original.pdf',
        storage_disconnect=None,
        storage_binding={'revision': 'a' * 32},
        file_size_bytes=42,
        job_execution_id=9,
        name='Capacity',
        report_type='capacity_analysis',
        report_domain='kubernetes',
        source_kind='kubernetes',
        cluster_id='cluster',
        namespace=None,
        scope_asset_type='kubernetes_cluster',
        scope_asset_id='cluster',
        scope_asset_label_snapshot='Cluster',
        period='7d',
        output_format='pdf',
        sections_as_list=lambda: ['overview'],
        generated_by_id=2,
    )
    session = Mock()
    session.scalar.side_effect = [source, None]
    session.get.return_value = SimpleNamespace(
        username='operator',
        display_label='Operator',
        auth_source='local',
    )
    monkeypatch.setattr(
        revisions,
        'db',
        SimpleNamespace(
            session=session,
            engine=SimpleNamespace(dialect=SimpleNamespace(name='postgresql')),
        ),
    )
    monkeypatch.setattr(revisions, 'storage_runtime_lock', lambda *_: nullcontext())
    monkeypatch.setattr(revisions, 'validate_report_instance', Mock())
    return source, session


def test_successor_keeps_original_artifact_and_creates_independent_request(source_report):
    source, session = source_report
    successor = revisions.prepare_publication_revision(source.id, actor_id=7)
    assert isinstance(successor, Report)
    assert successor.id is None
    assert successor.revision_number == 2
    assert len(successor.revision_series or '') == 32
    assert successor.status == 'requested'
    assert successor.name == source.name
    assert successor.report_type == source.report_type
    assert successor.scope_asset_id == source.scope_asset_id
    assert successor.period == source.period
    assert successor.sections == ['overview']
    assert successor.generated_by_id == 7
    assert successor.generated_by_username_snapshot == 'operator'
    assert successor.file_path is None
    assert successor.storage_binding is None
    assert successor.job_execution_id is None
    assert source.file_path == 's3:reports/original.pdf'
    assert source.storage_binding == {'revision': 'a' * 32}
    assert source.job_execution_id == 9
    assert source.generated_by_id == 2
    assert source.status == 'ready'
    session.add.assert_called_once_with(successor)
    session.commit.assert_called_once()
    session.delete.assert_not_called()


def test_unpublished_failed_request_is_retried_without_new_record(source_report):
    source, session = source_report
    source.file_path = None
    source.status = 'failed'
    assert revisions.prepare_publication_revision(source.id, actor_id=7) is source
    session.add.assert_not_called()


@pytest.mark.parametrize('state', ['disconnected', 'archived', 'stale', 'active'])
def test_revision_rejects_unqualified_source_before_mutation(source_report, state):
    source, session = source_report
    if state == 'disconnected':
        source.storage_disconnect = {'mode': 'disconnect'}
    elif state == 'archived':
        source.status = 'archived'
    elif state == 'stale':
        source.revision_series = 'a' * 32
        session.scalar.side_effect = [source, 12]
    else:
        session.scalar.side_effect = [source, 9]
    with pytest.raises(revisions.ReportRevisionError):
        revisions.prepare_publication_revision(source.id, actor_id=7)
    session.rollback.assert_called_once()
    session.add.assert_not_called()
    session.commit.assert_not_called()
    session.delete.assert_not_called()


def test_latest_revision_appends_to_same_series(source_report):
    source, session = source_report
    source.revision_series = 'a' * 32
    source.revision_number = 4
    session.scalar.side_effect = [source, source.id, None]
    successor = revisions.prepare_publication_revision(source.id, actor_id=7)
    assert successor.revision_series == source.revision_series
    assert successor.revision_number == 5
    session.commit.assert_called_once()


def test_legacy_record_does_not_invent_revision_history(source_report):
    source, session = source_report
    assert revisions.revision_history(source) == {}
    session.scalar.assert_not_called()
    session.scalars.assert_not_called()


def test_history_projects_only_metadata_for_selected_page(source_report, monkeypatch):
    source, session = source_report
    source.revision_series = 'a' * 32
    newer = SimpleNamespace(
        id=12,
        revision_number=2,
        status='failed',
        storage_disconnect=None,
        file_path=None,
        created_at=None,
    )
    older = SimpleNamespace(
        id=11,
        revision_number=1,
        status='ready',
        storage_disconnect=None,
        file_path=source.file_path,
        created_at=None,
    )
    session.scalar.side_effect = [12]
    pagination = Mock(return_value=([newer, older], {'page': 1, 'total_items': 2, 'per_page': 5}))
    monkeypatch.setattr(revisions, 'paginate_select', pagination)
    result = revisions.revision_history(source, page=1)
    assert result['latest_id'] == 12
    assert result['items'][0]['is_latest']
    assert result['items'][0]['status'] == 'Failed'
    assert not result['items'][0]['has_reference']
    assert result['items'][1]['is_viewing']
    assert result['items'][1]['has_reference']
    assert 'file_path' not in result['items'][1]
    assert pagination.call_args.kwargs['allowed_per_page'] == (5,)
