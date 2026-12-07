"""Report candidate readback must qualify bytes and clean up synthetic artifacts."""

from asyncio import CancelledError
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from app.reports.storage import service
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


def test_readback_requires_isolated_supported_backend() -> None:
    backend = Mock()

    with pytest.raises(ValueError, match='isolated verification'):
        verify_report_storage_backend(
            backend,
            'unsupported',
            require_readback=True,
        )

    for backend_name in ('local', 's3'):
        with pytest.raises(ValueError, match='isolated verification'):
            verify_report_storage_backend(
                backend,
                backend_name,
                publish_readiness=True,
                require_readback=True,
            )

    backend.save_file.assert_not_called()


def test_local_candidate_readback_and_cleanup(tmp_path: Path) -> None:
    from app.reports.storage.local import LocalReportStorage

    backend = LocalReportStorage(root_dir=tmp_path)

    result = verify_report_storage_backend(
        backend,
        'local',
        require_readback=True,
    )

    assert result['backend'] == 'local'
    assert result['verified'] is True
    assert result['readback_verified'] is True
    assert result['cleanup_confirmed'] is True
    assert result['readiness'] is None
    assert not backend.exists(result['object_key'])
    assert not any(path.is_file() for path in tmp_path.rglob('*'))


@pytest.mark.parametrize('retry_error', [OSError, CancelledError, AttributeError])
def test_source_file_removed_even_when_remote_cleanup_retry_fails(
    retry_error: type[BaseException],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    backend = Mock()
    monkeypatch.setattr(service, 'NamedTemporaryFile', lambda **kw: NamedTemporaryFile(dir=tmp_path, **kw))
    sources: list[Path] = []
    initial = OSError('synthetic first delete failure')
    retry = retry_error('synthetic private retry detail')
    backend.delete.side_effect = [initial, retry]
    backend.exists.return_value = True

    def save_file(*, source_path: Path, object_key: str):
        assert source_path.is_file()
        sources.append(source_path)
        return SimpleNamespace(uri='s3:fixture', object_key=object_key, size_bytes=source_path.stat().st_size)

    backend.save_file.side_effect = save_file
    expected = initial if retry_error is OSError else retry
    with Flask(__name__).app_context(), pytest.raises(type(expected)) as raised:
        verify_report_storage_backend(backend, 's3')
    assert raised.value is expected
    assert backend.delete.call_count == 2
    assert len(sources) == 1 and not sources[0].exists()
    assert 'synthetic private retry detail' not in caplog.text
