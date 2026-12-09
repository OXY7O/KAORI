"""Synthetic Archive probes clean only their attempted keys and fail closed."""

from asyncio import CancelledError
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError

from app.platform_operations.data_lifecycle import storage_candidate
from app.platform_operations.data_lifecycle.retention import archive_reader


@pytest.fixture
def probe(tmp_path, monkeypatch):
    monkeypatch.setattr(storage_candidate, 'uuid4', lambda: SimpleNamespace(hex='synthetic-id'))
    check_readback = Mock()
    monkeypatch.setattr(archive_reader, '_verify_stored_file', check_readback)
    root = 'prefix/archive-storage-verification/synthetic-id'
    keys = [f'{root}/data.jsonl.gz', f'{root}/manifest.json']
    backend = Mock(prefix='prefix')
    backend.save_file.side_effect = lambda source, relative_key: SimpleNamespace(object_key=f'prefix/{relative_key}')
    backend.exists.return_value = False
    return backend, tmp_path, keys, check_readback


@pytest.mark.parametrize('error', [TypeError('internal defect'), CancelledError('cleanup interrupted')])
def test_unexpected_cleanup_keeps_original_error_and_attempts_remaining_key(probe, error):
    backend, root, keys, _ = probe
    backend.delete.side_effect = [error, None]
    with pytest.raises(type(error)) as raised:
        storage_candidate.verify_archive_synthetic_backend(backend, root)
    assert raised.value is error
    assert [call.args[0] for call in backend.delete.call_args_list] == keys
    backend.exists.assert_called_once_with(keys[1])


@pytest.mark.parametrize('surviving_key', [False, True])
def test_storage_error_or_surviving_object_never_qualifies_target(probe, surviving_key):
    backend, root, keys, _ = probe
    if surviving_key:
        backend.exists.side_effect = [True, False]
    else:
        backend.delete.side_effect = [
            ClientError({'Error': {'Code': 'AccessDenied', 'Message': 'private-object-key'}}, 'DeleteObject'),
            None,
        ]
    with pytest.raises(RuntimeError, match=r'^Synthetic object cleanup could not be confirmed\.$') as raised:
        storage_candidate.verify_archive_synthetic_backend(backend, root)
    assert 'private-object-key' not in str(raised.value)
    assert [call.args[0] for call in backend.delete.call_args_list] == keys


def test_lost_upload_response_cleans_only_the_intended_attempted_key(probe):
    backend, root, keys, readback = probe
    error = OSError('upload response lost')
    backend.save_file.side_effect = error
    with pytest.raises(OSError) as raised:
        storage_candidate.verify_archive_synthetic_backend(backend, root)
    assert raised.value is error
    backend.save_file.assert_called_once()
    backend.delete.assert_called_once_with(keys[0])
    backend.exists.assert_called_once_with(keys[0])
    readback.assert_not_called()


def test_success_still_requires_exact_readback_and_cleanup_for_both_keys(probe):
    backend, root, keys, readback = probe
    assert storage_candidate.verify_archive_synthetic_backend(backend, root) is None
    assert [call.kwargs['object_key'] for call in readback.call_args_list] == keys
    assert [call.args[0] for call in backend.delete.call_args_list] == keys
    assert [call.args[0] for call in backend.exists.call_args_list] == keys
