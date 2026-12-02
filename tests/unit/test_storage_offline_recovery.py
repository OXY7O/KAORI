"""Offline recovery authority and bounded provider-read tests."""

import hashlib
from unittest.mock import Mock

import pytest

from app.artifact_storage import offline_archive_recovery as recovery


def test_recovery_requires_independent_owner_only_file(tmp_path):
    path = tmp_path / 'reader.json'
    path.write_text('{}')
    path.chmod(0o644)
    with pytest.raises(ValueError):
        recovery._private_file(path, 1024)
    path.chmod(0o600)
    assert recovery._private_file(path, 1024) == b'{}'


def test_recovery_rejects_outside_scope():
    with pytest.raises(ValueError):
        recovery._object('reports/file', 7, 'a' * 64, 'archives')


def test_recovery_streams_and_verifies_actual_bytes(tmp_path):
    storage = Mock()
    storage.bucket = 'archive-bucket'
    storage.stat.return_value.size_bytes = 7
    body = Mock()
    body.iter_chunks.return_value = iter([b'content'])
    storage.client.get_object.return_value = {'Body': body, 'ContentLength': 7}
    recovery._download(storage, ('archives/one', 7, hashlib.sha256(b'content').hexdigest()), tmp_path)
    assert (tmp_path / 'archives/one').read_bytes() == b'content'
    body.close.assert_called_once()
    storage.client.delete_object.assert_not_called()
    storage.client.put_object.assert_not_called()


def test_same_size_changed_content_rejected(tmp_path):
    storage = Mock()
    storage.bucket = 'archive-bucket'
    storage.stat.return_value.size_bytes = 7
    body = Mock()
    body.iter_chunks.return_value = iter([b'changed'])
    storage.client.get_object.return_value = {'Body': body, 'ContentLength': 7}
    with pytest.raises(ValueError, match='checksum'):
        recovery._download(storage, ('archives/one', 7, hashlib.sha256(b'content').hexdigest()), tmp_path)
    body.close.assert_called_once()
