"""Retained purge receipt and complete-object verification regressions."""

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.platform_operations.data_lifecycle.retention import retained_purge as purge


def _archive():
    return SimpleNamespace(
        id='archive-1',
        domain='generated_report',
        storage_backend='s3',
        data_object_key='archives/data',
        manifest_object_key='archives/manifest',
        data_uri='s3:archives/data',
        manifest_uri='s3:archives/manifest',
        size_bytes=10,
        manifest_size_bytes=20,
        checksum_sha256='a' * 64,
        manifest_checksum_sha256='b' * 64,
        metadata_json={
            'supplemental_artifacts': [
                {
                    'storage_backend': 's3',
                    'uri': 's3:archives/supplement',
                    'object_key': 'archives/supplement',
                    'size_bytes': 30,
                    'checksum_sha256': 'c' * 64,
                },
            ]
        },
    )


def test_exact_object_set_includes_supplements_and_manifest():
    assert [key for key, _, _ in purge._objects(_archive())] == [
        'archives/supplement',
        'archives/data',
        'archives/manifest',
    ]


@pytest.mark.parametrize('change', ['foreign_uri', 'duplicate_key', 'missing_checksum'])
def test_invalid_registry_evidence_denied(change):
    row = _archive()
    if change == 'foreign_uri':
        row.data_uri = 'local:archives/data'
    elif change == 'duplicate_key':
        row.manifest_object_key, row.manifest_uri = row.data_object_key, row.data_uri
    else:
        row.manifest_checksum_sha256 = None
    with pytest.raises(ValueError):
        purge._objects(row)


def test_receipt_is_bound_to_exact_object_scope():
    row = _archive()
    objects = purge._objects(row)
    binding = {'revision': 'a' * 32}
    fingerprint = purge._identity(row, binding, objects)
    receipt = {'schema_version': 1, 'fingerprint': fingerprint, 'started_at': datetime.now(UTC).isoformat()}
    purge._require_receipt(receipt, fingerprint)
    with pytest.raises(ValueError):
        purge._require_receipt(receipt, purge._identity(row, {'revision': 'b' * 32}, objects))
    with pytest.raises(ValueError):
        purge._require_receipt(receipt, purge._identity(row, binding, objects[:-1]))


def test_missing_object_without_intent_is_denied():
    backend = Mock()
    backend.exists.return_value = False
    with pytest.raises(ValueError):
        purge._verify_remaining(backend, purge._objects(_archive()), allow_missing=False)
    backend.delete.assert_not_called()


def test_missing_object_with_existing_intent_can_be_retried():
    backend = Mock()
    backend.exists.return_value = False
    purge._verify_remaining(backend, purge._objects(_archive()), allow_missing=True)
    backend.delete.assert_not_called()


def test_legacy_selection_denied_before_registry_query(monkeypatch):
    monkeypatch.setattr(purge, 'runtime_selection', lambda *_: SimpleNamespace(source='legacy'))
    db = Mock()
    monkeypatch.setattr(purge, 'db', db)
    with pytest.raises(ValueError):
        purge._lock_eligible('archive-1', 'generated_report', 365)
    assert not db.mock_calls


def test_intent_committed_before_any_delete(monkeypatch):
    row = _archive()
    row.status = 'ready'
    binding = {'revision': 'a' * 32}
    keys = {key for key, _, _ in purge._objects(row)}
    backend = Mock()
    backend.exists.side_effect = lambda key: key in keys
    db = Mock()
    committed = []

    def commit():
        assert row.status == 'purge_failed'
        assert row.metadata_json[purge._RECEIPT_KEY]['fingerprint'] == purge._identity(
            row,
            binding,
            purge._objects(row),
        )
        committed.append(True)

    def delete(key):
        assert committed
        keys.remove(key)

    db.session.commit.side_effect = commit
    backend.delete.side_effect = delete
    monkeypatch.setattr(purge, 'db', db)
    monkeypatch.setattr(purge, '_lock_eligible', Mock(return_value=row))
    monkeypatch.setattr(purge, '_require_no_other_references', Mock())
    monkeypatch.setattr(purge, '_open_target', lambda *_: nullcontext((backend, binding)))
    monkeypatch.setattr(purge, '_verify_remaining', Mock())
    assert purge._purge_locked(row.id, row.domain, 365) is row
    assert not keys
    assert len(committed) == 1
    assert purge._lock_eligible.call_count == 2


def test_intent_commit_failure_prevents_delete(monkeypatch):
    row = _archive()
    row.status = 'ready'
    backend = Mock()
    db = Mock()
    db.session.commit.side_effect = RuntimeError('commit failed')
    monkeypatch.setattr(purge, 'db', db)
    monkeypatch.setattr(purge, '_lock_eligible', Mock(return_value=row))
    monkeypatch.setattr(purge, '_require_no_other_references', Mock())
    monkeypatch.setattr(purge, '_open_target', lambda *_: nullcontext((backend, {'revision': 'a' * 32})))
    monkeypatch.setattr(purge, '_verify_remaining', Mock())
    with pytest.raises(RuntimeError, match='commit failed'):
        purge._purge_locked(row.id, row.domain, 365)
    backend.delete.assert_not_called()
