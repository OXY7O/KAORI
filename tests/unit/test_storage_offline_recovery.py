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


def test_committed_catalog_trust_and_target_digest_are_checked():
    import json

    target = {'endpoint_url': 'https://objects.example.invalid', 'bucket': 'archive-bucket',
              'region': 'us-east-1', 'prefix': 'archives', 'force_path_style': True}
    reader = {**target, 'schema_version': 1, 'domain': 'archive', 'access_key_id': 'reader',
              'secret_access_key': 'synthetic', 'ca_sha256': 'system'}
    revision = 'a' * 32
    digest = hashlib.sha256(json.dumps(
        ['archive', revision, *target.values(), 'system'], separators=(',', ':'),
    ).encode()).hexdigest()
    row = {
        'backend': 's3', 'locator': {'profile_name': 'archive', 'backend': 's3',
            's3_endpoint_url': target['endpoint_url'], 's3_bucket': target['bucket'],
            's3_region': target['region'], 's3_prefix': target['prefix'],
            's3_force_path_style': True},
        'data_key': 'archives/data', 'data_uri': 's3:archives/data', 'data_size': 1, 'data_checksum': 'b' * 64,
        'manifest_key': 'archives/manifest', 'manifest_uri': 's3:archives/manifest',
        'manifest_size': 1, 'manifest_checksum': 'c' * 64, 'supplements': [], 'ca_sha256': 'system',
        'binding': {'schema_version': 1, 'domain': 'archive', 'backend': 's3', 'revision': revision,
                    'target_digest': digest, 'object_keys': ['archives/data', 'archives/manifest']},
    }
    assert recovery._profile(row, reader)[0] == target
    with pytest.raises(ValueError, match='trust differs'):
        recovery._profile(row, {**reader, 'ca_sha256': 'd' * 64})
    row['binding']['target_digest'] = 'e' * 64
    with pytest.raises(ValueError, match='target differs'):
        recovery._profile(row, reader)
