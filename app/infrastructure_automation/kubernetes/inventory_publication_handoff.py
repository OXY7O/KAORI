"""Local IPC to the installed inventory writer; never carries provider credentials."""

from __future__ import annotations

import json
import os
import re
import socket
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol
from uuid import UUID

from app.security.authority_files import read_authority_file
from app.security.local_publication_ipc import peer_uid, read_frame, send_frame

AUTHORITY = Path('/run/kaori/inventory-publication-authority')
SOCKET_PATH = Path('/run/kaori/inventory-publication/publisher.sock')
_FINGERPRINT = re.compile(r'[a-f0-9]{64}')


def _positive(value: object) -> bool:
    return type(value) is int and 0 < value < 2**63


@dataclass(frozen=True, slots=True)
class PublisherScope:
    cluster: str
    connection: int
    provider_id: int
    web_uid: int
    writer_uid: int


@dataclass(frozen=True, slots=True)
class PublicationDispatch:
    scope: PublisherScope
    actor: int
    review_event: int

    def request(self) -> dict[str, object]:
        return {'actor': self.actor, 'connection': self.scope.connection, 'review_event': self.review_event}

    def receipt(self, fingerprint: str) -> dict[str, object]:
        return {'review_event': self.review_event, 'fingerprint': fingerprint, 'version': 1, 'status': 'published'}


@dataclass(frozen=True, slots=True)
class PublicationIntent:
    """Short-lived, DB-derived operation held only in the writer process."""

    operation: str
    dispatch: PublicationDispatch
    fingerprint: str
    expires: datetime

    @property
    def connection(self) -> int:
        return self.dispatch.scope.connection

    @property
    def cluster(self) -> str:
        return self.dispatch.scope.cluster

    @property
    def actor(self) -> int:
        return self.dispatch.actor

    @property
    def review_event(self) -> int:
        return self.dispatch.review_event

    @property
    def writer_uid(self) -> int:
        return self.dispatch.scope.writer_uid

    def current(self) -> bool:
        return (
            timedelta(0) < self.expires - datetime.now(UTC) <= timedelta(minutes=5)
            and publisher_scope() == self.dispatch.scope
        )


class CommittedInventoryReceipt(Protocol):
    @property
    def fingerprint(self) -> str: ...

    @property
    def version(self) -> int: ...

    @property
    def execution_authorized(self) -> bool: ...


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate inventory publisher scope field')
        result[key] = value
    return result


def publisher_scope() -> PublisherScope | None:
    """One root-owned scope per connection; never read a per-review intent file."""
    raw = read_authority_file(AUTHORITY, 'publisher-scope.json', max_bytes=1024)
    if raw is None:
        return None
    try:
        data = json.loads(raw, object_pairs_hook=_unique_pairs)
        integers = {'connection', 'provider_id', 'web_uid', 'writer_uid'}
        if (
            not isinstance(data, dict)
            or set(data) != integers | {'cluster'}
            or any(not _positive(data[key]) for key in integers)
            or data['web_uid'] == data['writer_uid']
            or str(UUID(data['cluster'])) != data['cluster']
        ):
            return None
        return PublisherScope(**data)
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
        return None


def socket_ready(scope: PublisherScope) -> bool:
    try:
        info = SOCKET_PATH.lstat()
        return (
            os.geteuid() == scope.web_uid
            and stat.S_ISSOCK(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o660
            and info.st_uid == scope.writer_uid
        )
    except OSError:
        return False


def for_review(*, actor: int, connection: int, review_event: int) -> PublicationDispatch | None:
    scope = publisher_scope()
    if (
        scope is None
        or not _positive(actor)
        or not _positive(review_event)
        or not _positive(connection)
        or connection != scope.connection
        or not socket_ready(scope)
    ):
        return None
    return PublicationDispatch(scope, actor, review_event)


def submit(dispatch: PublicationDispatch) -> str | None:
    """Return the acknowledged fingerprint, never silently retry a request."""
    if publisher_scope() != dispatch.scope or not socket_ready(dispatch.scope):
        raise ValueError('Inventory publisher unavailable')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(15)
        channel.connect(str(SOCKET_PATH))
        if peer_uid(channel) != dispatch.scope.writer_uid or publisher_scope() != dispatch.scope:
            raise ValueError('Inventory publisher peer unqualified')
        send_frame(channel, dispatch.request())
        response = read_frame(channel)
        fingerprint = response.get('fingerprint')
        if (
            not isinstance(fingerprint, str)
            or _FINGERPRINT.fullmatch(fingerprint) is None
            or type(response.get('version')) is not int
            or type(response.get('review_event')) is not int
            or response != dispatch.receipt(fingerprint)
        ):
            return None
        return fingerprint


def publication_ready(dispatch: PublicationDispatch) -> bool:
    """Check the live writer, not merely the existence of its Unix socket."""
    try:
        if publisher_scope() != dispatch.scope or not socket_ready(dispatch.scope):
            return False
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(2)
            channel.connect(str(SOCKET_PATH))
            if peer_uid(channel) != dispatch.scope.writer_uid or publisher_scope() != dispatch.scope:
                return False
            send_frame(channel, dispatch.request() | {'action': 'status'})
            response = read_frame(channel)
            return (
                type(response.get('review_event')) is int
                and response.get('ready') is True
                and response == {'action': 'status', 'review_event': dispatch.review_event, 'ready': True}
            )
    except (OSError, ValueError):
        return False


def serve_one(
    channel: socket.socket,
    scope: PublisherScope,
    *,
    publish: Callable[[PublicationDispatch], CommittedInventoryReceipt],
    status: Callable[[PublicationDispatch], bool] | None = None,
) -> None:
    """Authenticate the peer and accept only canonical review references."""
    if os.geteuid() != scope.writer_uid or peer_uid(channel) != scope.web_uid or publisher_scope() != scope:
        raise ValueError('Inventory requester peer unqualified')
    frame = read_frame(channel)
    is_status = frame.get('action') == 'status'
    if is_status:
        if status is None:
            raise ValueError('Inventory readiness unavailable')
        frame = {key: value for key, value in frame.items() if key != 'action'}
    if (
        set(frame) != {'actor', 'connection', 'review_event'}
        or any(not _positive(value) for value in frame.values())
        or frame['connection'] != scope.connection
        or publisher_scope() != scope
    ):
        raise ValueError('Inventory publication request unqualified')
    dispatch = PublicationDispatch(scope, int(str(frame['actor'])), int(str(frame['review_event'])))
    if is_status:
        assert status is not None
        send_frame(
            channel, {'action': 'status', 'review_event': dispatch.review_event, 'ready': status(dispatch) is True}
        )
        return
    result = publish(dispatch)
    if (
        _FINGERPRINT.fullmatch(result.fingerprint) is None
        or type(result.version) is not int
        or result.version != 1
        or result.execution_authorized is not False
    ):
        raise ValueError('Inventory publication receipt unqualified')
    send_frame(channel, dispatch.receipt(result.fingerprint))
