"""One exact approved inventory operation to a distinct deployment publisher.

No credential, inventory payload, provider path or command is accepted here.
This module does not enroll an identity or create a listener.
"""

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


@dataclass(frozen=True, slots=True)
class PublicationIntent:
    operation: str
    cluster: str
    actor: int
    connection: int
    review_event: int
    web_uid: int
    writer_uid: int
    fingerprint: str
    expires: datetime

    def current(self) -> bool:
        return timedelta(0) < self.expires - datetime.now(UTC) <= timedelta(minutes=5)

    def request(self) -> dict[str, object]:
        return {
            'operation': self.operation,
            'actor': self.actor,
            'connection': self.connection,
            'review_event': self.review_event,
        }

    def receipt(self) -> dict[str, object]:
        return {'operation': self.operation, 'fingerprint': self.fingerprint, 'version': 1, 'status': 'published'}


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
            raise ValueError('Duplicate inventory publication authority field')
        result[key] = value
    return result


def intent() -> PublicationIntent | None:
    raw = read_authority_file(AUTHORITY, 'intent.json', max_bytes=2048)
    if raw is None:
        return None
    try:
        data = json.loads(raw, object_pairs_hook=_unique_pairs)
        integers = {'actor', 'connection', 'review_event', 'web_uid', 'writer_uid'}
        if not isinstance(data, dict) or set(data) != integers | {'operation', 'cluster', 'fingerprint', 'expires'}:
            return None
        if any(type(data[key]) is not int or not 0 < data[key] < 2**63 for key in integers):
            return None
        if data['web_uid'] == data['writer_uid']:
            return None
        if any(str(UUID(data[key])) != data[key] for key in ('operation', 'cluster')):
            return None
        if not isinstance(data['fingerprint'], str) or re.fullmatch(r'[a-f0-9]{64}', data['fingerprint']) is None:
            return None
        expires = datetime.fromisoformat(data['expires'])
        if expires.utcoffset() != timedelta(0):
            return None
        approved = PublicationIntent(**(data | {'expires': expires}))
        return approved if approved.current() else None
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
        return None


def socket_ready(approved: PublicationIntent) -> bool:
    try:
        info = SOCKET_PATH.lstat()
        return (
            approved.current()
            and os.geteuid() == approved.web_uid
            and stat.S_ISSOCK(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o660
            and info.st_uid == approved.writer_uid
        )
    except OSError:
        return False


def for_review(*, actor: int, connection: int, review_event: int) -> PublicationIntent | None:
    approved = intent()
    if approved is None or (actor, connection, review_event) != (
        approved.actor,
        approved.connection,
        approved.review_event,
    ):
        return None
    return approved if socket_ready(approved) else None


def submit(approved: PublicationIntent) -> bool:
    """Never silently retry, including a disconnect after a successful write."""
    if intent() != approved or not socket_ready(approved):
        raise ValueError('Inventory publisher unavailable')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(15)
        channel.connect(str(SOCKET_PATH))
        if peer_uid(channel) != approved.writer_uid or not approved.current() or intent() != approved:
            raise ValueError('Inventory publisher peer unqualified')
        send_frame(channel, approved.request())
        response = read_frame(channel)
        return response == approved.receipt() and type(response.get('version')) is int


def serve_one(
    channel: socket.socket,
    approved: PublicationIntent,
    *,
    publish: Callable[[PublicationIntent], CommittedInventoryReceipt],
) -> None:
    """Writer verifies the peer and only acknowledges a durably committed exact receipt."""
    if os.geteuid() != approved.writer_uid or peer_uid(channel) != approved.web_uid or intent() != approved:
        raise ValueError('Inventory requester peer unqualified')
    frame = read_frame(channel)
    if (
        frame != approved.request()
        or any(type(frame[key]) is not int for key in ('actor', 'connection', 'review_event'))
        or not approved.current()
        or intent() != approved
    ):
        raise ValueError('Inventory publication request unqualified')
    result = publish(approved)
    if (
        result.fingerprint != approved.fingerprint
        or type(result.version) is not int
        or result.version != 1
        or result.execution_authorized is not False
    ):
        raise ValueError('Inventory publication receipt unqualified')
    send_frame(channel, approved.receipt())
