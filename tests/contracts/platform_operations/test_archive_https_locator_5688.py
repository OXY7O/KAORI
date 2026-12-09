"""Exact transport-only scope regressions; no S3 or database I/O."""

import pytest

from app.platform_operations.data_lifecycle.retention.https_migration import _candidate_locator, _origin

_OLD = 'http://minio.example.invalid:9000'
_TARGET = {
    'profile_name': 'archive',
    'backend': 's3',
    's3_bucket': 'example',
    's3_region': 'us-east-1',
    's3_prefix': 'archives',
    's3_endpoint_url': 'https://minio.example.invalid:9000',
    's3_force_path_style': True,
}


def _previous():
    return {**_TARGET, 's3_endpoint_url': _OLD, 's3_force_path_style': False}


def test_exact_transport_change_preserves_scope():
    before = _previous()
    assert _candidate_locator(before, _TARGET, _OLD) == _TARGET
    assert before == _previous()


@pytest.mark.parametrize(
    'change',
    [
        {'s3_bucket': 'foreign'},
        {'s3_region': 'eu-west-1'},
        {'s3_prefix': 'foreign'},
        {'profile_name': 'report'},
        {'backend': 'local'},
        {'s3_force_path_style': True},
        {'s3_endpoint_url': 'http://foreign.example.invalid:9000'},
    ],
)
def test_scope_drift_denied(change):
    with pytest.raises(ValueError):
        _candidate_locator({**_previous(), **change}, _TARGET, _OLD)


@pytest.mark.parametrize(
    'endpoint',
    [
        'http://user@minio.example.invalid:9000',
        'http://minio.example.invalid:9000/path',
        'http://minio.example.invalid:9000?query',
        'http://minio.example.invalid',
        'https://minio.example.invalid:9000',
    ],
)
def test_invalid_old_origin_denied(endpoint):
    with pytest.raises(ValueError):
        _origin(endpoint, 'http')
