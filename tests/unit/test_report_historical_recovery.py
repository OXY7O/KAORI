"""Exact, non-destructive historical Report reconnect (#5907)."""

from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage.runtime_state import RuntimeSelection
from app.reports.storage import historical_recovery as recovery


@pytest.fixture
def disconnected(monkeypatch):
    profile = {
        'endpoint_url': 'https://storage.example.invalid',
        'bucket': 'old-bucket',
        'region': 'us-east-1',
        'prefix': 'reports',
        'force_path_style': True,
    }
    row = SimpleNamespace(
        id=7,
        status='ready',
        file_path=None,
        storage_binding=None,
        file_size_bytes=42,
        storage_disconnect={
            'schema_version': 1,
            'mode': 'disconnect',
            'original_destination': profile,
            'original_uri': 's3:reports/old.pdf',
            'original_size_bytes': 42,
            'original_binding': None,
        },
    )
    monkeypatch.setattr(recovery, 'development_report_storage', lambda: True)
    monkeypatch.setattr(recovery, '_locked_report', lambda _: row)
    return row, profile


def test_original_identity_and_scope_are_preserved(disconnected):
    row, profile = disconnected
    evidence, actual, key, size, scope = recovery._evidence(row)
    assert evidence == row.storage_disconnect
    assert actual == profile
    assert key == 'reports/old.pdf' and size == 42
    assert len(scope) == 64
    row.storage_disconnect['original_uri'] = 's3:reports/other.pdf'
    assert recovery._evidence(row)[4] != scope


@pytest.mark.parametrize(
    'field, value',
    [
        ('original_uri', 's3:archives/other.pdf'),
        ('original_uri', 's3:reports/../other.pdf'),
        ('original_size_bytes', 43),
        ('original_binding', None),
    ],
)
def test_reconnect_rejects_invalid_or_incomplete_evidence(disconnected, field, value):
    row, _ = disconnected
    if field == 'original_binding':
        row.storage_disconnect.pop(field)
    else:
        row.storage_disconnect[field] = value
    with pytest.raises(ValueError):
        recovery._evidence(row)


def test_bound_reader_requires_no_replacement_credentials(disconnected):
    row, _ = disconnected
    row.storage_disconnect['original_binding'] = {'revision': 'a' * 32}
    scope = recovery._evidence(row)[4]
    selected = RuntimeSelection('committed', 'local', None, 5)
    assert recovery.stage_reconnect(7, scope, access_key='', secret_key='', selection=selected) is None
    with pytest.raises(ValueError, match='existing exact bound reader'):
        recovery.stage_reconnect(7, scope, access_key='other', secret_key='other', selection=selected)


def test_stale_scope_never_stages_credentials(disconnected):
    selected = RuntimeSelection('committed', 'local', None, 5)
    with pytest.raises(ValueError, match='changed'):
        recovery.stage_reconnect(7, 'stale', access_key='other', secret_key='other', selection=selected)


def test_removed_legacy_env_requires_independent_trust(disconnected, monkeypatch):
    _, profile = disconnected
    legacy = Mock(side_effect=ValueError('not declared'))
    trust = Mock(return_value=None)
    monkeypatch.setattr(recovery.cutover, 'legacy_report_destination', legacy)
    monkeypatch.setattr(recovery, 'require_new_target_trust', trust)
    assert recovery._original_trust(profile) is None
    trust.assert_called_once_with(profile['endpoint_url'])


class _Cancellation(BaseException):
    pass


@pytest.mark.parametrize('readback_outcome', ['ready', 'missing', 'canceled'])
@pytest.mark.parametrize('bound', [True, False])
def test_reconnect_commits_exact_reader_and_job_or_rolls_back(disconnected, monkeypatch, readback_outcome, bound):
    from app.artifact_storage import runtime_lock, runtime_state
    from app.platform_operations.jobs import service as jobs
    from app.reports.storage import recovery as apply_service

    row, profile = disconnected
    binding = {
        'revision': 'a' * 32,
        'target_digest': 'b' * 64,
        'domain': 'report',
        'backend': 's3',
        'object_keys': ['reports/old.pdf'],
    }
    row.storage_disconnect['original_binding'] = binding if bound else None
    evidence = row.storage_disconnect
    scope = recovery._evidence(row)[4]
    job = SimpleNamespace(
        status='running',
        requested_by_user_id=9,
        payload_json={
            'reconnect_report_id': 7,
            'reconnect_scope': scope,
            'reader_revision': None if bound else binding['revision'],
            'epoch': 5,
            'auth_generation': 3,
            '_progress': {},
        },
    )
    actor = SimpleNamespace(is_active=True, is_external=False, auth_session_version=3, has_permission=lambda _: True)
    authority = SimpleNamespace(
        active_source='committed',
        phase='idle',
        epoch=5,
        active_backend='local',
        active_revision=None,
        active_receipt={},
    )
    events = []
    session = Mock()
    session.rollback.side_effect = lambda: events.append('rollback')
    session.get.side_effect = [actor, authority]

    @contextmanager
    def fence(_domain, *, exclusive):
        assert exclusive
        try:
            yield
        finally:
            events.append('fence released')

    monkeypatch.setattr(recovery, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(runtime_lock, 'storage_runtime_lock', fence)
    monkeypatch.setattr(recovery, 'require_exclusive_runtime_lock', Mock())
    monkeypatch.setattr(
        runtime_state, 'require_committed_selection', lambda *a: RuntimeSelection('committed', 'local', None, 5)
    )
    monkeypatch.setattr(apply_service, 'require_recovery_job', Mock(return_value=job))
    monkeypatch.setattr(recovery, 'require_exact_binding', Mock(return_value=binding))
    monkeypatch.setattr(recovery.cutover, 'require_custodied_generation', Mock(return_value=SimpleNamespace(**profile)))
    backend = Mock()
    monkeypatch.setattr(recovery, 'open_committed_s3', lambda *a, **k: nullcontext(backend))
    fault = _Cancellation('readback canceled') if readback_outcome == 'canceled' else ValueError('missing object')
    readback_ok = readback_outcome == 'ready'
    readback = Mock(return_value='digest') if readback_ok else Mock(side_effect=fault)
    monkeypatch.setattr(recovery, '_read_digest', readback)
    qualify_new = Mock(return_value=binding) if readback_ok else Mock(side_effect=fault)
    monkeypatch.setattr(recovery, '_qualify_new_reader', qualify_new)
    audit = Mock()
    monkeypatch.setattr(recovery, 'stage_operational_activity', audit)
    succeed = Mock()
    monkeypatch.setattr(jobs, 'mark_job_succeeded', succeed)
    if readback_ok:
        result = recovery.apply_reconnect(10, 'task')
        assert result['outcome'] == 'reconnected'
        assert row.file_path == 's3:reports/old.pdf'
        assert row.storage_binding == binding
        assert row.storage_disconnect is None
        assert audit.call_args.kwargs['metadata']['disconnect_evidence'] == evidence
        succeed.assert_called_once()
        assert events == ['fence released']
    else:
        with pytest.raises(type(fault)) as captured:
            recovery.apply_reconnect(10, 'task')
        assert captured.value is fault
        assert events == ['rollback', 'fence released']
        assert row.file_path is None and row.storage_disconnect == evidence
        session.rollback.assert_called_once()
        succeed.assert_not_called()
        audit.assert_not_called()
    if bound:
        readback.assert_called_once_with(backend, 'reports/old.pdf', 42)
        qualify_new.assert_not_called()
    else:
        qualify_new.assert_called_once_with(binding['revision'], profile, 'reports/old.pdf', 42)
        readback.assert_not_called()
    session.delete.assert_not_called()
    session.commit.assert_not_called()
    assert authority.active_backend == 'local' and authority.epoch == 5


@pytest.mark.parametrize(
    'changed, message',
    [
        ('inactive_actor', 'actor is unqualified'),
        ('external_actor', 'actor is unqualified'),
        ('revoked_permission', 'actor is unqualified'),
        ('stale_auth_generation', 'actor is unqualified'),
        ('stale_epoch', 'Active storage changed'),
        ('transition_in_progress', 'Active storage changed'),
        ('stale_scope', 'Disconnected report changed'),
    ],
)
def test_reconnect_rejects_changed_authority_before_reader_access(disconnected, monkeypatch, changed, message):
    from app.artifact_storage import runtime_lock, runtime_state
    from app.platform_operations.jobs import service as jobs
    from app.reports.storage import recovery as apply_service

    row, _ = disconnected
    evidence = row.storage_disconnect
    scope = recovery._evidence(row)[4]
    job = SimpleNamespace(
        status='running',
        requested_by_user_id=9,
        payload_json={
            'reconnect_report_id': 7,
            'reconnect_scope': scope,
            'reader_revision': 'a' * 32,
            'epoch': 5,
            'auth_generation': 3,
        },
    )
    actor = SimpleNamespace(
        is_active=True,
        is_external=False,
        auth_session_version=3,
        has_permission=lambda _: True,
    )
    authority = SimpleNamespace(
        active_source='committed',
        phase='idle',
        epoch=5,
        active_backend='local',
        active_revision=None,
        active_receipt={},
    )
    if changed == 'inactive_actor':
        actor.is_active = False
    elif changed == 'external_actor':
        actor.is_external = True
    elif changed == 'revoked_permission':
        actor.has_permission = lambda _: False
    elif changed == 'stale_auth_generation':
        actor.auth_session_version += 1
    elif changed == 'stale_epoch':
        authority.epoch += 1
    elif changed == 'transition_in_progress':
        authority.phase = 'transitioning'
    elif changed == 'stale_scope':
        job.payload_json['reconnect_scope'] = 'stale'

    session = Mock()
    session.get.side_effect = [actor, authority]
    monkeypatch.setattr(recovery, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(runtime_lock, 'storage_runtime_lock', lambda *a, **k: nullcontext())
    monkeypatch.setattr(recovery, 'require_exclusive_runtime_lock', Mock())
    monkeypatch.setattr(
        runtime_state, 'require_committed_selection', lambda *a: RuntimeSelection('committed', 'local', None, 5)
    )
    monkeypatch.setattr(apply_service, 'require_recovery_job', Mock(return_value=job))
    new_reader = Mock()
    bound_reader = Mock()
    audit = Mock()
    succeed = Mock()
    monkeypatch.setattr(recovery, '_qualify_new_reader', new_reader)
    monkeypatch.setattr(recovery, 'open_committed_s3', bound_reader)
    monkeypatch.setattr(recovery, 'stage_operational_activity', audit)
    monkeypatch.setattr(jobs, 'mark_job_succeeded', succeed)

    with pytest.raises(ValueError, match=message):
        recovery.apply_reconnect(10, 'task')

    assert row.file_path is None
    assert row.storage_binding is None
    assert row.storage_disconnect == evidence
    new_reader.assert_not_called()
    bound_reader.assert_not_called()
    audit.assert_not_called()
    succeed.assert_not_called()
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
    session.delete.assert_not_called()


def test_unbound_recovery_rechecks_writer_reservation_before_provider_read(disconnected, monkeypatch):
    _, profile = disconnected
    row = SimpleNamespace(**profile, verified_target_digest=None)
    monkeypatch.setattr(recovery.cutover, '_row', Mock(return_value=row))
    monkeypatch.setattr(recovery, 'retained_reader_digest', Mock(return_value='a' * 64))
    guard = Mock(side_effect=ValueError('Original reader conflicts with an admitted Report writer.'))
    monkeypatch.setattr(recovery, 'require_original_reader_reservation', guard)
    reader = Mock()
    monkeypatch.setattr(recovery, 'CommittedS3Storage', reader)

    with pytest.raises(ValueError, match='admitted Report writer'):
        recovery._qualify_new_reader('a' * 32, profile, 'reports/old.pdf', 42)

    guard.assert_called_once_with(profile)
    reader.assert_not_called()
    assert row.verified_target_digest is None
