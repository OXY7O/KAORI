"""Explicit one-shot Report publication IPC; no credential persistence."""

from __future__ import annotations

import json
import os
import socket
import stat
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from app.security.authority_files import read_authority_file
from app.security.local_publication_ipc import peer_uid, read_frame, send_frame

AUTHORITY = Path('/run/kaori/report-publication-authority')
SOCKET_PATH = Path('/run/kaori/report-publication/writer.sock')


@dataclass(frozen=True, slots=True)
class PublicationIntent:
    operation: str
    cluster: str
    actor: int
    web_uid: int
    writer_uid: int
    expires: datetime

    def current(self) -> bool:
        return timedelta(0) < self.expires - datetime.now(UTC) <= timedelta(minutes=5)


def intent() -> PublicationIntent | None:
    raw = read_authority_file(AUTHORITY, 'intent.json')
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        if set(data) != {'operation', 'cluster', 'actor', 'web_uid', 'writer_uid', 'expires'}:
            return None
        if any(type(data[key]) is not int or data[key] <= 0 for key in ('actor', 'web_uid', 'writer_uid')):
            return None
        if data['web_uid'] == data['writer_uid']:
            return None
        if any(str(UUID(data[key])) != data[key] for key in ('operation', 'cluster')):
            return None
        expires = datetime.fromisoformat(data['expires'])
        if expires.utcoffset() != timedelta(0):
            return None
        result = PublicationIntent(
            data['operation'], data['cluster'], data['actor'], data['web_uid'], data['writer_uid'], expires
        )
        return result if result.current() else None
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def socket_ready(approved: PublicationIntent) -> bool:
    try:
        info = SOCKET_PATH.lstat()
        return (
            approved.current()
            and os.geteuid() == approved.web_uid
            and stat.S_ISSOCK(info.st_mode)
            and info.st_uid == approved.writer_uid
            and stat.S_IMODE(info.st_mode) == 0o660
        )
    except OSError:
        return False


def submit(approved: PublicationIntent, payload: dict[str, object]) -> bool:
    """Single synchronous handoff; any incomplete result is uncertain, never replay."""
    if intent() != approved or not socket_ready(approved):
        raise ValueError('Publication handoff unavailable')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(20)
        connection.connect(str(SOCKET_PATH))
        if peer_uid(connection) != approved.writer_uid or not approved.current():
            raise ValueError('Publication peer unqualified')
        send_frame(connection, {'operation': approved.operation, 'actor': approved.actor, 'payload': payload})
        response = read_frame(connection)
        return response == {
            'operation': approved.operation,
            'cluster': approved.cluster,
            'version': 1,
            'status': 'published',
        }
