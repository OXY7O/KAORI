"""The writer socket is checked before it accepts any peer."""

import stat
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import report_publication_handoff_writer as writer


@pytest.mark.parametrize(
    'mode',
    [stat.S_IFSOCK | 0o600, stat.S_IFSOCK | 0o666, stat.S_IFSOCK | 0o670, stat.S_IFREG | 0o660, stat.S_IFLNK | 0o660],
)
def test_rejects_unexpected_socket_type_or_mode(mode):
    endpoint = Mock()
    endpoint.lstat.return_value = SimpleNamespace(st_mode=mode)
    with pytest.raises(ValueError, match='Private writer socket required'):
        writer._require_writer_socket_mode(endpoint)


def test_accepts_expected_socket_type_and_mode():
    endpoint = Mock()
    endpoint.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660)
    writer._require_writer_socket_mode(endpoint)
    endpoint.lstat.assert_called_once_with()
