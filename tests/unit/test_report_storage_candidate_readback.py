"""Report candidate readback must qualify bytes and clean up synthetic artifacts."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.reports.storage.service import verify_report_storage_backend


@pytest.mark.parametrize('mode', ['exact', 'wrong', 'extra', 'denied'])
def test_candidate_readback_and_cleanup(tmp_path: Path, mode: str) -> None:
    backend = Mock()
    downloaded = tmp_path / 'probe.txt'

    def save_file(*, source_path, object_key):
        expected = source_path.read_bytes()
        if mode == 'exact':
            downloaded.write_bytes(expected)
        elif mode == 'wrong':
            downloaded.write_bytes(b'wrong')
        elif mode == 'extra':
            downloaded.write_bytes(expected + b'extra')
        return SimpleNamespace(uri='s3:probe', object_key=object_key, size_bytes=len(expected))

    backend.save_file.side_effect = save_file
    backend.exists.side_effect = [True, False]
    if mode == 'denied':
        backend.build_download_path.side_effect = RuntimeError('GET denied')
    else:
        backend.build_download_path.return_value = downloaded
    if mode == 'denied':
        with pytest.raises(RuntimeError, match='GET denied'):
            verify_report_storage_backend(backend, 's3', require_readback=True)
    else:
        result = verify_report_storage_backend(backend, 's3', require_readback=True)
        assert result['verified'] is (mode == 'exact')
        assert result['readback_verified'] is (mode == 'exact')
        assert result['cleanup_confirmed'] is True
        assert result['readiness'] is None
    backend.delete.assert_called_once()
    backend.build_download_path.assert_called_once()
    assert not downloaded.exists()


def test_readback_requires_inactive_s3_candidate() -> None:
    backend = Mock()
    with pytest.raises(ValueError, match='inactive S3'):
        verify_report_storage_backend(backend, 'local', require_readback=True)
    with pytest.raises(ValueError, match='inactive S3'):
        verify_report_storage_backend(backend, 's3', publish_readiness=True, require_readback=True)
    backend.save_file.assert_not_called()
