"""Installer-owned grant delivery on an isolated local Unix channel."""

from __future__ import annotations

import base64
import os
import socket
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from app.infrastructure_automation.kubernetes.inventory_publication_handoff import (
    PublicationDispatch,
    PublicationIntent,
)
from app.security.local_publication_ipc import peer_uid, read_frame, send_frame
from scripts.devcontainer.inventory_editor_grant import stage_editor_grant

_LIMIT = 4096
_ENCODED_LIMIT = 4 * ((_LIMIT + 2) // 3)


def send_grant(connection: socket.socket, grant: bytes) -> None:
    """Send only the signed grant and require an authenticated installer receipt."""
    if type(grant) is not bytes or not 0 < len(grant) <= _LIMIT or peer_uid(connection) != 0:
        raise ValueError('Protected installer grant channel unavailable.')
    connection.settimeout(3)
    send_frame(connection, {'grant': base64.b64encode(grant).decode('ascii')})
    if read_frame(connection) != {'status': 'staged'}:
        raise ValueError('Protected installer did not confirm grant delivery.')


def deliver_to_installer(socket_path: Path, grant: bytes) -> None:
    """Connect to the installer-selected socket; never take this path from HTTP."""
    if not socket_path.is_absolute():
        raise ValueError('Grant socket must be an absolute installer path.')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(3)
        channel.connect(str(socket_path))
        send_grant(channel, grant)


def receive_grant(
    connection: socket.socket,
    *,
    dispatch: PublicationDispatch,
    reviewer_uid: int,
    reviewer_id: int,
    directory: Path,
    resolve: Callable[[PublicationDispatch], tuple[PublicationIntent, int]],
    clock: Callable[[], datetime],
) -> bool:
    """Stage only the configured review; peer data never selects a scope or path."""
    connection.settimeout(3)
    staged = False
    try:
        if (
            os.geteuid() != 0
            or type(reviewer_uid) is not int
            or not 0 < reviewer_uid < 2**32 - 1
            or reviewer_uid in (dispatch.scope.web_uid, dispatch.scope.writer_uid)
            or peer_uid(connection) != reviewer_uid
            or type(reviewer_id) is not int
            or not 0 < reviewer_id < 2**63
            or reviewer_id == dispatch.actor
        ):
            raise ValueError('Wrong reviewer credential or peer.')
        frame = read_frame(connection)
        encoded = frame.get('grant')
        if set(frame) != {'grant'} or not isinstance(encoded, str) or not 0 < len(encoded) <= _ENCODED_LIMIT:
            raise ValueError('Invalid signed grant frame.')
        grant = base64.b64decode(encoded, validate=True)
        if not 0 < len(grant) <= _LIMIT or base64.b64encode(grant).decode('ascii') != encoded:
            raise ValueError('Invalid grant encoding.')
        intent, reviewer = resolve(dispatch)
        if intent.dispatch != dispatch or type(reviewer) is not int or reviewer != reviewer_id:
            raise ValueError('The configured approval changed.')
        stage_editor_grant(directory, intent, grant, now=clock())
        staged = True
    except (OSError, ValueError, RecursionError):
        pass
    try:
        connection.settimeout(3)
        send_frame(connection, {'status': 'staged' if staged else 'refused'})
    except OSError:
        pass
    return staged


def serve_grants(
    listener: socket.socket,
    *,
    dispatch: PublicationDispatch,
    reviewer_uid: int,
    reviewer_id: int,
    directory: Path,
    resolve: Callable[[PublicationDispatch], tuple[PublicationIntent, int]],
    clock: Callable[[], datetime],
    stop_requested: Callable[[], bool],
) -> bool:
    """Run the installer-owned, single-approval receiver on an inherited local socket.

    The installer owns creation/permissions of the listener and its directory.
    A refused or closed connection is not a successful grant and does not stop
    the receiver; the trusted lifetime callback and fixed dispatch bound retries.
    """
    if (
        os.geteuid() != 0
        or listener.family != socket.AF_UNIX
        or listener.type != socket.SOCK_STREAM
        or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        or type(reviewer_uid) is not int
        or not 0 < reviewer_uid < 2**32 - 1
        or reviewer_uid in (dispatch.scope.web_uid, dispatch.scope.writer_uid)
        or type(reviewer_id) is not int
        or not 0 < reviewer_id < 2**63
        or reviewer_id == dispatch.actor
    ):
        raise ValueError('Protected grant listener is not qualified.')
    listener.settimeout(0.5)
    while not stop_requested():
        try:
            connection, _ = listener.accept()
        except TimeoutError:
            continue
        with connection:
            if stop_requested():
                return False
            if receive_grant(
                connection,
                dispatch=dispatch,
                reviewer_uid=reviewer_uid,
                reviewer_id=reviewer_id,
                directory=directory,
                resolve=resolve,
                clock=clock,
            ):
                return True
    return False


@contextmanager
def installer_listener(directory: Path, *, reviewer_gid: int) -> Iterator[socket.socket]:
    """Bind the fixed grant socket in an installer-owned directory; never remove a pre-existing endpoint.

    The directory is provisioned outside any editor mount. Its parent chain is
    controlled by the installer; the open directory descriptor pins the inode
    for socket creation, permission changes and cleanup.
    """
    if (
        os.geteuid() != 0
        or not directory.is_absolute()
        or directory.resolve(strict=True) != directory
        or type(reviewer_gid) is not int
        or not 0 < reviewer_gid < 2**32 - 1
    ):
        raise ValueError('Protected grant socket directory is not qualified.')
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    name = 'grant.sock'
    identity: tuple[int, int] | None = None
    try:
        info = os.fstat(fd)
        if info.st_uid != 0 or info.st_gid != reviewer_gid or stat.S_IMODE(info.st_mode) != 0o710:
            raise ValueError('Protected grant socket directory is not qualified.')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(f'/proc/self/fd/{fd}/{name}')
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            identity = info.st_dev, info.st_ino
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != 0:
                raise ValueError('Unexpected protected grant socket.')
            os.chown(name, 0, reviewer_gid, dir_fd=fd, follow_symlinks=False)
            os.chmod(name, 0o660, dir_fd=fd)
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if (
                (info.st_dev, info.st_ino) != identity
                or not stat.S_ISSOCK(info.st_mode)
                or info.st_uid != 0
                or info.st_gid != reviewer_gid
                or stat.S_IMODE(info.st_mode) != 0o660
            ):
                raise ValueError('Protected grant socket ownership or permissions refused.')
            listener.listen(2)
            yield listener
    finally:
        try:
            if identity is not None:
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    if (info.st_dev, info.st_ino) == identity and stat.S_ISSOCK(info.st_mode):
                        os.unlink(name, dir_fd=fd)
        finally:
            os.close(fd)
