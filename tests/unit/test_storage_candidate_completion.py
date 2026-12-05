"""Candidate completion must share the canonical terminal transaction."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import database_cutover as cutover
from app.platform_operations.jobs import service as jobs


@pytest.mark.parametrize('domain', ['report', 'archive'])
def test_proof_and_success_share_canonical_commit(monkeypatch, domain: str) -> None:
    revision = 'a' * 32
    scope = (
        ('report_storage', 'verify_backend', 'report_storage_backend', 's3-candidate')
        if domain == 'report'
        else ('data_lifecycle', 'verify_storage_candidate', 'archive_storage_candidate', 's3')
    )
    key = 'config_fingerprint' if domain == 'report' else 'revision'
    job = SimpleNamespace(
        status='running',
        celery_task_id='synthetic-task',
        job_type=scope[0],
        operation=scope[1],
        scope_type=scope[2],
        scope_key=scope[3],
        payload_json={key: revision},
    )
    row = SimpleNamespace(revision=revision, verified_target_digest=None)
    session = Mock()
    session.get.return_value = job
    monkeypatch.setattr(cutover, 'db', SimpleNamespace(session=session))
    latest = Mock(return_value=row)
    monkeypatch.setattr(cutover, 'latest_candidate', latest)
    monkeypatch.setattr(cutover, 'candidate_qualification_digest', lambda *_: 'digest')

    def succeed(task_id, **kwargs):
        assert task_id == 'synthetic-task'
        assert row.verified_target_digest == 'digest'
        assert job.payload_json['verification_evidence']['candidate_revision'] == revision
        assert kwargs['result_reference'] == revision
        session.commit()

    monkeypatch.setattr(jobs, 'mark_job_succeeded', succeed)
    assert (
        cutover.commit_verified_generation(
            domain,
            revision,
            'digest',
            1,
            task_id='synthetic-task',
            readback_verified=domain == 'report',
        )['verified']
        is True
    )
    session.get.assert_called_once_with(cutover.JobExecution, 1, with_for_update=True, populate_existing=True)
    latest.assert_called_once_with(cutover._MODELS[domain], lock=True)
    session.commit.assert_called_once_with()


@pytest.mark.parametrize('status', ['cancel_requested', 'canceled', 'succeeded', 'failed'])
def test_terminal_or_canceling_job_never_stages_proof(monkeypatch, status: str) -> None:
    session = Mock()
    session.get.return_value = SimpleNamespace(status=status)
    monkeypatch.setattr(cutover, 'db', SimpleNamespace(session=session))
    latest = Mock()
    succeed = Mock()
    monkeypatch.setattr(cutover, 'latest_candidate', latest)
    monkeypatch.setattr(jobs, 'mark_job_succeeded', succeed)
    with pytest.raises(ValueError, match='unqualified'):
        cutover.commit_verified_generation('report', 'a' * 32, 'digest', 1, task_id='synthetic-task')
    latest.assert_not_called()
    succeed.assert_not_called()
    session.commit.assert_not_called()


def test_superseded_candidate_never_stages_proof(monkeypatch) -> None:
    revision = 'a' * 32
    session = Mock()
    session.get.return_value = SimpleNamespace(
        status='running',
        celery_task_id='synthetic-task',
        job_type='report_storage',
        operation='verify_backend',
        scope_type='report_storage_backend',
        scope_key='s3-candidate',
        payload_json={'config_fingerprint': revision},
    )
    row = SimpleNamespace(revision='b' * 32, verified_target_digest=None)
    monkeypatch.setattr(cutover, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(cutover, 'latest_candidate', Mock(return_value=row))
    succeed = Mock()
    monkeypatch.setattr(jobs, 'mark_job_succeeded', succeed)
    with pytest.raises(ValueError, match='target changed'):
        cutover.commit_verified_generation(
            'report', revision, 'digest', 1, task_id='synthetic-task', readback_verified=True
        )
    assert row.verified_target_digest is None
    assert 'verification_evidence' not in session.get.return_value.payload_json
    succeed.assert_not_called()
    session.commit.assert_not_called()


def test_report_completion_requires_readback(monkeypatch) -> None:
    revision = 'a' * 32
    session = Mock()
    session.get.return_value = SimpleNamespace(
        status='running',
        celery_task_id='synthetic-task',
        job_type='report_storage',
        operation='verify_backend',
        scope_type='report_storage_backend',
        scope_key='s3-candidate',
        payload_json={'config_fingerprint': revision},
    )
    monkeypatch.setattr(cutover, 'db', SimpleNamespace(session=session))
    latest = Mock()
    succeed = Mock()
    monkeypatch.setattr(cutover, 'latest_candidate', latest)
    monkeypatch.setattr(jobs, 'mark_job_succeeded', succeed)
    with pytest.raises(ValueError, match='readback'):
        cutover.commit_verified_generation('report', revision, 'digest', 1, task_id='synthetic-task')
    latest.assert_not_called()
    succeed.assert_not_called()
    session.commit.assert_not_called()
