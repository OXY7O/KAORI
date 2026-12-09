"""Non-destructive historical S3 disposition (#5907)."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage.runtime_state import RuntimeSelection
from app.reports.export import service as export
from app.reports.generated import service as generated
from app.reports.storage import historical_handling as handling
from app.reports.storage import service as storage


@pytest.fixture
def historical(monkeypatch):
    selection = RuntimeSelection('legacy', None, None, 4)
    profile = {
        'endpoint_url': 'https://storage.example.invalid',
        'bucket': 'old-bucket',
        'region': 'us-east-1',
        'prefix': 'reports',
        'force_path_style': True,
    }
    row = SimpleNamespace(
        id=7,
        file_path='s3:reports/old.pdf',
        file_size_bytes=42,
        storage_binding=None,
        storage_disconnect=None,
        updated_at='old-timestamp',
        status='ready',
        job_execution_id=None,
    )
    session = Mock()
    session.scalars.return_value.all.return_value = [row]
    session.scalar.return_value = None
    monkeypatch.setattr(handling, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(handling, 'development_report_storage', lambda: True)
    monkeypatch.setattr(handling, 'require_exclusive_runtime_lock', Mock())
    monkeypatch.setattr(handling.cutover, 'legacy_report_destination', lambda: profile)
    monkeypatch.setattr(handling.cutover, '_row', lambda *a: SimpleNamespace(**{**profile, 'bucket': 'new-bucket'}))
    audit = Mock()
    monkeypatch.setattr(handling, 'stage_operational_activity', audit)
    return selection, row, session, audit


def _decision(selection):
    return {
        'historical_handling': 'disconnect',
        'historical_ack': 'true',
        'historical_scope': handling.historical_presentation(selection)['scope'],
    }


def test_default_retains_and_does_not_modify_records(historical):
    selection, row, session, audit = historical
    decision = handling.parse_historical_choice({}, selection, target_backend='s3', target_revision='new')
    assert decision == {'mode': 'retain'}
    assert (
        handling.stage_historical_disconnect(
            selection,
            decision,
            target_backend='s3',
            target_revision='new',
            actor_id=1,
        )
        == 0
    )
    assert row.storage_disconnect is None
    assert row.file_path == 's3:reports/old.pdf'
    session.flush.assert_not_called()
    audit.assert_not_called()


def test_disconnect_preserves_original_evidence_without_deletion_or_commit(historical):
    selection, row, session, audit = historical
    decision = handling.parse_historical_choice(
        _decision(selection),
        selection,
        target_backend='s3',
        target_revision='new',
    )
    assert (
        handling.stage_historical_disconnect(
            selection,
            decision,
            target_backend='s3',
            target_revision='new',
            actor_id=9,
        )
        == 1
    )
    assert row.status == 'ready'
    assert row.file_path is None and row.storage_binding is None
    assert row.file_size_bytes == 42
    assert row.storage_disconnect['original_uri'] == 's3:reports/old.pdf'
    assert row.storage_disconnect['original_destination']['bucket'] == 'old-bucket'
    assert row.storage_disconnect['original_updated_at'] == 'old-timestamp'
    assert row.storage_disconnect['actor_id'] == 9
    session.delete.assert_not_called()
    session.commit.assert_not_called()
    session.flush.assert_called_once()
    audit.assert_called_once()


@pytest.mark.parametrize('change', ['ack', 'scope', 'credentials'])
def test_disconnect_requires_explicit_current_review(historical, change):
    selection, row, session, audit = historical
    values = _decision(selection)
    if change == 'ack':
        values.pop('historical_ack')
    elif change == 'scope':
        values['historical_scope'] = 'stale'
    else:
        values['legacy_access_key_id'] = 'synthetic-reader'
    with pytest.raises(ValueError):
        handling.parse_historical_choice(values, selection, target_backend='s3', target_revision='new')
    assert row.storage_disconnect is None
    session.flush.assert_not_called()
    audit.assert_not_called()


@pytest.mark.parametrize('change', ['estate', 'job'])
def test_worker_rechecks_scope_and_generation_jobs(historical, change):
    selection, row, session, audit = historical
    decision = handling.parse_historical_choice(
        _decision(selection),
        selection,
        target_backend='s3',
        target_revision='new',
    )
    if change == 'estate':
        row.file_size_bytes = 43
    else:
        session.scalar.return_value = 1
    with pytest.raises(ValueError):
        handling.stage_historical_disconnect(
            selection,
            decision,
            target_backend='s3',
            target_revision='new',
            actor_id=9,
        )
    assert row.storage_disconnect is None
    assert row.file_path == 's3:reports/old.pdf'
    session.flush.assert_not_called()
    audit.assert_not_called()


def test_credential_rotation_cannot_disconnect(historical, monkeypatch):
    selection, row, session, audit = historical
    profile = handling.cutover.legacy_report_destination()
    monkeypatch.setattr(handling.cutover, '_row', lambda *a: SimpleNamespace(**profile))
    with pytest.raises(ValueError, match='credential rotation'):
        handling.parse_historical_choice(
            _decision(selection),
            selection,
            target_backend='s3',
            target_revision='new',
        )
    assert row.storage_disconnect is None


def test_disconnected_reader_never_probes_or_falls_back(monkeypatch):
    row = SimpleNamespace(
        id=7,
        status='ready',
        file_path=None,
        storage_binding=None,
        storage_disconnect={
            'original_uri': 's3:reports/old.pdf',
        },
    )
    monkeypatch.setattr(storage, 'probe_report_artifact', lambda *_: pytest.fail('unexpected legacy probe'))
    monkeypatch.setattr(storage, 'storage_runtime_lock', lambda *_: nullcontext())
    monkeypatch.setattr(storage, 'build_report_download_path', lambda *_: pytest.fail('unexpected fallback'))
    access = storage.probe_report_record(row)
    assert access['state'] == 'disconnected' and access['reachable'] is None
    assert generated._get_file_state(row, access)['label'] == 'Storage Disconnected'
    assert generated.get_report_artifact_access_notice(row, access) is None
    with pytest.raises(storage.ReportStorageUnavailable, match='disconnected'):
        storage.build_report_record_download_path(row)

    session = Mock()
    session.get.return_value = row
    monkeypatch.setattr(export, 'db', SimpleNamespace(session=session))
    monkeypatch.setattr(export, 'storage_runtime_lock', lambda *_: nullcontext())
    success, message, path = export.get_download_file_path(7)
    assert success is False and path is None and 'disconnected' in message


def test_committed_s3_to_local_detaches_exact_reviewed_revision(historical, monkeypatch):
    _, row, session, audit = historical
    from app.artifact_storage import artifact_binding

    selection = RuntimeSelection('committed', 's3', 'a' * 32, 7, 'b' * 64)
    profile = handling.cutover.legacy_report_destination()
    monkeypatch.setattr(
        handling.cutover,
        'require_custodied_generation',
        lambda *_: SimpleNamespace(
            **profile,
            approved_target_digest=selection.target_digest,
        ),
    )
    binding = {
        'revision': selection.revision,
        'backend': 's3',
        'domain': 'report',
        'target_digest': selection.target_digest,
        'object_keys': ['reports/old.pdf'],
    }
    row.storage_binding = binding
    monkeypatch.setattr(artifact_binding, 'build_artifact_binding', lambda *a, **k: binding)
    values = _decision(selection)
    decision = handling.parse_historical_choice(values, selection, target_backend='local', target_revision=None)
    assert (
        handling.stage_historical_disconnect(
            selection,
            decision,
            target_backend='local',
            target_revision=None,
            actor_id=9,
        )
        == 1
    )
    assert row.storage_disconnect['original_binding'] == binding
    assert row.storage_disconnect['source_epoch'] == 7
    assert row.file_path is None and row.storage_binding is None
    assert row.status == 'ready'
    session.commit.assert_not_called()
    session.delete.assert_not_called()
    audit.assert_called_once()


@pytest.mark.parametrize(
    'values, expected',
    [
        ({}, 'retain'),
        ({'historical_handling': 'retain'}, 'retain'),
        ({'historical_handling': 'disconnect', 'historical_ack': 'true'}, 'disconnect'),
    ],
)
def test_early_acknowledgement_accepts_explicit_choice(values, expected):
    assert handling.validate_historical_acknowledgement(values) == expected


@pytest.mark.parametrize(
    'values, message',
    [
        ({'historical_handling': 'disconnect'}, 'Acknowledge the loss'),
        ({'historical_handling': 'disconnect', 'historical_ack': 'false'}, 'Acknowledge the loss'),
        ({'historical_handling': 'retain', 'historical_ack': 'true'}, 'Choose a valid'),
        ({'historical_handling': 'invalid'}, 'Choose a valid'),
        (
            {'historical_handling': 'disconnect', 'historical_ack': 'true', 'legacy_access_key_id': 'synthetic'},
            'Leave original reader credentials empty',
        ),
    ],
)
def test_early_acknowledgement_rejects_invalid_choice_without_storage_io(values, message, monkeypatch):
    scope = Mock(side_effect=AssertionError('Unexpected historical scope lookup'))
    monkeypatch.setattr(handling, '_scope', scope)
    with pytest.raises(ValueError, match=message):
        handling.validate_historical_acknowledgement(values)
    scope.assert_not_called()
