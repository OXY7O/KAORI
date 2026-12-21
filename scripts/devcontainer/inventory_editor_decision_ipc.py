"""One bounded decision frame between the protected Authentication and reviewer services."""

from __future__ import annotations

import re
import socket

from flask import Flask
from sqlalchemy.exc import SQLAlchemyError

from app.access.authentication.action_proof import ActionProofDenied
from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublicationReviewDenied
from app.infrastructure_automation.kubernetes.inventory_review_confirmation import commit_inventory_approval_with_proof
from app.security.local_publication_ipc import peer_uid, read_frame, send_frame
from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

_FIELDS = {'checker_id', 'session_generation', 'request_event_id', 'expected_request', 'proof_handle'}


def _peer(connection: socket.socket, expected_uid: int) -> bool:
    return (
        type(expected_uid) is int and 0 < expected_uid < 2**32 - 1
        and connection.family == socket.AF_UNIX and connection.type == socket.SOCK_STREAM
        and peer_uid(connection) == expected_uid
    )


def send_inventory_decision(
    connection: socket.socket, *, reviewer_uid: int, checker_id: int, session_generation: int,
    request_event_id: int, expected_request: str, proof_handle: str,
) -> None:
    """Send an explicit decision only to the installer-selected peer; never retry."""
    if not _peer(connection, reviewer_uid):
        raise ActionProofDenied('Protected reviewer peer was not admitted.')
    connection.settimeout(3)
    try:
        send_frame(connection, {
            'checker_id': checker_id, 'session_generation': session_generation, 'request_event_id': request_event_id,
            'expected_request': expected_request, 'proof_handle': proof_handle,
        })
        reply = read_frame(connection)
    except (OSError, ValueError, RecursionError):
        raise OSError('Reviewer decision outcome is unknown; read committed state.') from None
    if reply == {'status': 'committed'}:
        return
    if reply == {'status': 'refused'}:
        raise ActionProofDenied('Protected reviewer refused the decision.')
    raise OSError('Reviewer decision outcome is unknown; read committed state.')


def receive_inventory_decision(
    connection: socket.socket, *, authentication_uid: int, database_app: Flask, pending: PendingReviewerRequest,
) -> bool:
    """Consume one proof against installer-owned scope, without passwords, MFA or publishing."""
    if not _peer(connection, authentication_uid):
        return False
    status = 'refused'
    try:
        frame = read_frame(connection)
        checker = frame.get('checker_id')
        generation = frame.get('session_generation')
        event = frame.get('request_event_id')
        handle = frame.get('proof_handle')
        if (
            set(frame) == _FIELDS and type(checker) is int and checker == pending.checker_id
            and type(generation) is int and 0 < generation < 2**63
            and type(event) is int and event == pending.request_event_id
            and frame['expected_request'] == pending.request_fingerprint
            and isinstance(handle, str) and re.fullmatch(r'[A-Za-z0-9_-]{43}', handle)
        ):
            try:
                with database_app.app_context():
                    commit_inventory_approval_with_proof(
                        pending.intent, checker_id=checker, session_generation=generation,
                        request_event_id=pending.request_event_id, expected_request=pending.request_fingerprint,
                        proof_handle=handle,
                    )
            except (OSError, SQLAlchemyError):
                status = 'unknown'
            else:
                status = 'committed'
    except (ActionProofDenied, InventoryPublicationReviewDenied, OSError, ValueError, RecursionError):
        pass
    try:
        connection.settimeout(3)
        send_frame(connection, {'status': status})
    except OSError:
        pass
    return status == 'committed'
