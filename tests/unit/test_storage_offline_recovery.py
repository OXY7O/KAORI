"""Offline recovery authority and bounded provider-read tests."""

import hashlib
import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from botocore.response import StreamingBody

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
    target = {
        'endpoint_url': 'https://objects.example.invalid',
        'bucket': 'archive-bucket',
        'region': 'us-east-1',
        'prefix': 'archives',
        'force_path_style': True,
    }
    reader = {
        **target,
        'schema_version': 1,
        'domain': 'archive',
        'access_key_id': 'reader',
        'secret_access_key': 'synthetic',
        'ca_sha256': 'system',
    }
    revision = 'a' * 32
    digest = hashlib.sha256(
        json.dumps(
            ['archive', revision, *target.values(), 'system'],
            separators=(',', ':'),
        ).encode()
    ).hexdigest()
    row = {
        'backend': 's3',
        'locator': {
            'profile_name': 'archive',
            'backend': 's3',
            's3_endpoint_url': target['endpoint_url'],
            's3_bucket': target['bucket'],
            's3_region': target['region'],
            's3_prefix': target['prefix'],
            's3_force_path_style': True,
        },
        'data_key': 'archives/data',
        'data_uri': 's3:archives/data',
        'data_size': 1,
        'data_checksum': 'b' * 64,
        'manifest_key': 'archives/manifest',
        'manifest_uri': 's3:archives/manifest',
        'manifest_size': 1,
        'manifest_checksum': 'c' * 64,
        'supplements': [],
        'ca_sha256': 'system',
        'binding': {
            'schema_version': 1,
            'domain': 'archive',
            'backend': 's3',
            'revision': revision,
            'target_digest': digest,
            'object_keys': ['archives/data', 'archives/manifest'],
        },
    }
    assert recovery._profile(row, reader)[0] == target
    with pytest.raises(ValueError, match='trust differs'):
        recovery._profile(row, {**reader, 'ca_sha256': 'd' * 64})
    row['binding']['target_digest'] = 'e' * 64
    with pytest.raises(ValueError, match='target differs'):
        recovery._profile(row, reader)


def _write_private(path, content):
    path.write_bytes(content)
    path.chmod(0o600)


def _write_catalog(root, row):
    path = root / 'archive-recovery-catalog.json'
    raw = json.dumps({'schema_version': 1, 'archives': [row]}).encode()
    checkpoint_format = b'native-server-v2\n'
    _write_private(path, raw)
    _write_private(root / 'checkpoint-format', checkpoint_format)
    _write_private(
        root / 'SHA256SUMS',
        (
            f'{hashlib.sha256(checkpoint_format).hexdigest()}  checkpoint-format\n'
            f'{hashlib.sha256(raw).hexdigest()}  {path.name}\n'
        ).encode(),
    )
    return path


def test_catalog_checksum_mismatch_denied(tmp_path):
    path = _write_catalog(tmp_path, {'id': 'synthetic'})
    assert recovery._checkpoint_catalog(path)['archives'] == [{'id': 'synthetic'}]
    _write_private(path, b'{}')
    with pytest.raises(ValueError, match='checksum differs'):
        recovery._checkpoint_catalog(path)


@pytest.mark.parametrize('corrupt', [False, True])
def test_offline_recovery_publishes_only_verified_bundle(monkeypatch, tmp_path, corrupt):
    archive_id = '12345678-1234-1234-1234-123456789abc'
    data_key, manifest_key, supplement_key = 'archives/data', 'archives/manifest', 'archives/supplement'
    data, supplement = b'archive data', b'original report'

    def checksum(value):
        return hashlib.sha256(value).hexdigest()

    supplements = [
        {
            'storage_backend': 's3',
            'uri': f's3:{supplement_key}',
            'object_key': supplement_key,
            'size_bytes': len(supplement),
            'checksum_sha256': checksum(supplement),
        }
    ]
    manifest = json.dumps(
        {
            'archive_id': archive_id,
            'domain': 'generated_report',
            'supplemental_artifacts': supplements,
            'archive': {
                'object_key': data_key,
                'size_bytes': len(data),
                'checksum': {'algorithm': 'sha256', 'value': checksum(data)},
            },
        }
    ).encode()
    target = {
        'endpoint_url': 'https://objects.example.invalid',
        'bucket': 'archive-bucket',
        'region': 'us-east-1',
        'prefix': 'archives',
        'force_path_style': True,
    }
    revision = 'a' * 32
    target_digest = checksum(
        json.dumps(
            ['archive', revision, *target.values(), 'system'],
            separators=(',', ':'),
        ).encode()
    )
    row = {
        'id': archive_id,
        'domain': 'generated_report',
        'backend': 's3',
        'locator': {
            'profile_name': 'archive',
            'backend': 's3',
            **{f's3_{key}': value for key, value in target.items()},
        },
        'data_key': data_key,
        'data_uri': f's3:{data_key}',
        'data_size': len(data),
        'data_checksum': checksum(data),
        'manifest_key': manifest_key,
        'manifest_uri': f's3:{manifest_key}',
        'manifest_size': len(manifest),
        'manifest_checksum': checksum(manifest),
        'supplements': supplements,
        'ca_sha256': 'system',
        'binding': {
            'schema_version': 1,
            'domain': 'archive',
            'backend': 's3',
            'revision': revision,
            'target_digest': target_digest,
            'object_keys': sorted([data_key, manifest_key, supplement_key]),
        },
    }
    reader = {
        **target,
        'schema_version': 1,
        'domain': 'archive',
        'access_key_id': 'reader',
        'secret_access_key': 'synthetic',
        'ca_sha256': 'system',
    }
    catalog_path = _write_catalog(tmp_path, row)
    reader_path = tmp_path / 'reader.json'
    _write_private(reader_path, json.dumps(reader).encode())
    payloads = {
        data_key: data,
        manifest_key: manifest,
        supplement_key: b'x' * len(supplement) if corrupt else supplement,
    }
    storage = Mock(bucket='archive-bucket')
    storage.stat.side_effect = lambda key: SimpleNamespace(size_bytes=len(payloads[key]))

    def get_object(*, Bucket, Key):
        assert Bucket == 'archive-bucket'
        payload = payloads[Key]
        return {'Body': StreamingBody(BytesIO(payload), len(payload)), 'ContentLength': len(payload)}

    storage.client.get_object.side_effect = get_object
    monkeypatch.setattr(recovery, 'S3ArtifactStorage', Mock(return_value=storage))
    tmp_path.chmod(0o700)
    output = tmp_path / 'recovered'
    if corrupt:
        with pytest.raises(ValueError, match='checksum'):
            recovery.recover(catalog_path, reader_path, archive_id, output)
        assert not output.exists()
    else:
        assert recovery.recover(catalog_path, reader_path, archive_id, output) == 3
        assert (output / supplement_key).read_bytes() == supplement
        assert (output / data_key).read_bytes() == data
        assert (output / manifest_key).read_bytes() == manifest
    storage.client.close.assert_called_once()
    storage.client.put_object.assert_not_called()
    storage.client.delete_object.assert_not_called()
    assert not list(tmp_path.glob('.kaori-archive-recovery-*'))
