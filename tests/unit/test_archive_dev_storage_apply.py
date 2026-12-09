"""Global configuration contract for both artifact storage domains."""

from asyncio import CancelledError
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import configuration
from app.platform_operations.data_lifecycle import storage_apply


@pytest.fixture
def setup_configuration(monkeypatch):
    actor = SimpleNamespace(
        id=1, is_active=True, is_external=False, auth_session_version=2, has_permission=Mock(return_value=True)
    )
    session = Mock()
    session.get.return_value = actor
    authority = SimpleNamespace(phase='idle', epoch=0, active_source='legacy', active_receipt=None)
    monkeypatch.setattr(configuration, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(configuration, 'storage_configuration_available', lambda: True)
    monkeypatch.setattr(configuration, 'require_exclusive_runtime_lock', Mock())
    monkeypatch.setattr(configuration, 'require_configuration_quiescence', Mock())
    monkeypatch.setattr(configuration, '_locked_state', Mock(return_value=authority))
    monkeypatch.setattr(configuration, 'stage_operational_activity', Mock())
    monkeypatch.setattr(
        configuration,
        'stage_configured_local_profile',
        Mock(return_value=SimpleNamespace(revision='a' * 32, verified_digest='b' * 64)),
    )
    monkeypatch.setattr(configuration, '_verify_s3', Mock(return_value='b' * 64))
    return actor, session, authority


def _job(backend='local'):
    return SimpleNamespace(
        id=1,
        requested_by_user_id=1,
        status='running',
        payload_json={
            'configuration_only': True,
            'epoch': 0,
            'backend': backend,
            'revision': None if backend == 'local' else 'a' * 32,
            'auth_generation': 2,
            'local_path': '/managed/storage' if backend == 'local' else None,
            '_progress': {'percent': 10},
        },
    )


@pytest.mark.parametrize(
    'domain,permission',
    [('report', 'reports.manage_storage'), ('archive', 'platform_operations.manage_data_lifecycle')],
)
@pytest.mark.parametrize('backend', ['local', 's3'])
def test_global_configuration_selects_verified_target(setup_configuration, domain, permission, backend):
    actor, session, authority = setup_configuration
    receipt = configuration.stage_storage_configuration(domain, _job(backend))
    assert receipt['schema_version'] == 2
    assert receipt['estate_fingerprint'] is None
    assert receipt['target_digest'] == 'b' * 64
    assert authority.active_source == 'committed'
    assert authority.active_backend == backend
    assert authority.active_receipt == receipt
    assert authority.epoch == 1
    actor.has_permission.assert_called_once_with(permission)
    configuration.require_exclusive_runtime_lock.assert_any_call('report')
    configuration.require_exclusive_runtime_lock.assert_any_call('archive')
    assert configuration.require_configuration_quiescence.call_count == 2
    configuration.require_configuration_quiescence.assert_called_with(current_job_id=1)
    configuration.stage_operational_activity.assert_called_once()
    session.commit.assert_not_called()


@pytest.mark.parametrize('domain', ['report', 'archive'])
@pytest.mark.parametrize(
    'invalid',
    [{'auth_generation': 1}, {'historical_ack': True}, {'_progress': 'invalid'}, {'configuration_only': False}],
)
def test_configuration_rejects_stale_actor_and_unqualified_payload(setup_configuration, domain, invalid):
    _, _, authority = setup_configuration
    job = _job()
    job.payload_json.update(invalid)
    with pytest.raises(ValueError, match='unqualified'):
        configuration.stage_storage_configuration(domain, job)
    assert authority.active_source == 'legacy'
    configuration.stage_configured_local_profile.assert_not_called()


@pytest.mark.parametrize('domain', ['report', 'archive'])
def test_failed_verification_does_not_select_destination(setup_configuration, domain):
    _, _, authority = setup_configuration
    configuration._verify_s3.side_effect = ValueError('proof failed')
    with pytest.raises(ValueError, match='proof failed'):
        configuration.stage_storage_configuration(domain, _job('s3'))
    assert authority.active_source == 'legacy'
    assert authority.epoch == 0
    configuration.stage_operational_activity.assert_not_called()


def test_archive_worker_rolls_back_failed_verification(monkeypatch):
    session = Mock()
    monkeypatch.setattr(storage_apply, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(storage_apply, 'storage_configuration_available', lambda: True)
    monkeypatch.setattr(storage_apply, 'storage_runtime_pair_lock', nullcontext)
    monkeypatch.setattr(storage_apply, 'require_apply_job', Mock(return_value=_job()))
    monkeypatch.setattr(storage_apply, 'stage_storage_configuration', Mock(side_effect=ValueError('proof failed')))
    complete = Mock()
    monkeypatch.setattr(storage_apply, 'mark_job_succeeded', complete)
    with pytest.raises(ValueError, match='proof failed'):
        storage_apply.apply_storage_configuration(1, 'task')
    session.rollback.assert_called_once()
    complete.assert_not_called()


@pytest.mark.parametrize('phase', ['stage', 'completion'])
def test_cancelled_archive_apply_rolls_back_before_releasing_both_fences(monkeypatch, phase):
    events = []
    cancellation = CancelledError('archive apply interrupted')

    @contextmanager
    def pair_fence():
        events.append('lock')
        try:
            yield
        finally:
            events.append('unlock')

    def stage(domain, job):
        events.append('stage')
        assert domain == 'archive'
        if phase == 'stage':
            raise cancellation
        return {'epoch': 1}

    def complete(task_id, *, result_summary):
        events.append('complete_attempt')
        assert task_id == 'task'
        assert result_summary == {'epoch': 1, 'outcome': 'committed'}
        raise cancellation

    session = Mock()
    session.rollback.side_effect = lambda: events.append('rollback')
    monkeypatch.setattr(storage_apply, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(storage_apply, 'storage_configuration_available', lambda: True)
    monkeypatch.setattr(storage_apply, 'storage_runtime_pair_lock', pair_fence)
    job = Mock(return_value=_job())
    monkeypatch.setattr(storage_apply, 'require_apply_job', job)
    monkeypatch.setattr(storage_apply, 'stage_storage_configuration', stage)
    monkeypatch.setattr(storage_apply, 'mark_job_succeeded', complete)

    with pytest.raises(CancelledError) as raised:
        storage_apply.apply_storage_configuration(1, 'task')

    assert raised.value is cancellation
    job.assert_called_once_with(1, 'task', lock=True)
    assert events == ['lock', 'stage', *(['complete_attempt'] if phase == 'completion' else []), 'rollback', 'unlock']
    session.commit.assert_not_called()


@pytest.mark.parametrize('environment', ['development', 'staging', 'production'])
def test_postgresql_configuration_capability_is_environment_independent(monkeypatch, environment):
    from flask import Flask

    from app.artifact_storage import runtime_lock

    app = Flask(__name__)
    app.config['APP_ENV'] = environment
    app.extensions['sqlalchemy'] = object()
    monkeypatch.setattr(
        runtime_lock, 'db', SimpleNamespace(engine=SimpleNamespace(dialect=SimpleNamespace(name='postgresql')))
    )
    with app.app_context():
        assert runtime_lock.storage_configuration_available()


@pytest.mark.parametrize('domain,peer', [('archive', 'report'), ('report', 'archive')])
def test_shared_managed_directory_boundary_rejects_peer_and_external(tmp_path, domain, peer):
    from flask import Flask

    from app.artifact_storage.local_profile import validate_managed_local_directory

    app = Flask(__name__, instance_path=str(tmp_path))
    managed = tmp_path / 'artifact-storage'
    intended = managed / f'{domain}-uat'
    with app.app_context():
        assert validate_managed_local_directory(str(intended), domain=domain) == intended
        assert not intended.exists()
        for invalid in (managed, managed / peer, tmp_path / 'outside'):
            with pytest.raises(ValueError):
                validate_managed_local_directory(str(invalid), domain=domain)
        managed.mkdir()
        (managed / 'alias').symlink_to(tmp_path)
        with pytest.raises(ValueError):
            validate_managed_local_directory(str(managed / 'alias' / domain), domain=domain)


def test_configuration_quiescence_only_checks_storage_jobs(monkeypatch):
    session = Mock()
    session.scalar.return_value = None
    monkeypatch.setattr(configuration, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(configuration, 'require_exclusive_runtime_lock', Mock())
    configuration.require_configuration_quiescence(current_job_id=17)
    query = session.scalar.call_args_list[0].args[0]
    sql = str(query.compile(compile_kwargs={'literal_binds': True}))
    assert "job_type IN ('report_generation', 'report_schedule', 'report_storage', 'data_lifecycle')" in sql
    assert '!= 17' in sql
    assert session.scalar.call_count == 3
    session.scalar.return_value = 18
    with pytest.raises(ValueError, match='Storage operation estate is not quiescent'):
        configuration.require_configuration_quiescence(current_job_id=17)


@pytest.mark.parametrize(
    'reason,code',
    [
        ('Storage operation estate is not quiescent.', 'storage_configuration_busy'),
        ('Report and Archive storage directories overlap.', 'storage_configuration_local_overlap'),
        ('Storage configuration payload is unqualified.', 'storage_configuration_payload'),
        ('synthetic-private-value', 'storage_configuration_failed'),
    ],
)
def test_configuration_failure_reasons_are_bounded(reason, code):
    assert configuration.configuration_failure_code(ValueError(reason)) == code
    assert 'synthetic-private-value' not in configuration.configuration_failure_message(code)
