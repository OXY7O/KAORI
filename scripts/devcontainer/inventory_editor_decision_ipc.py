"""One bounded decision frame between the protected Authentication and reviewer services."""

from __future__ import annotations

import os
import re
import socket
import stat
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from flask import Flask
from sqlalchemy.exc import SQLAlchemyError

from app.access.authentication.action_proof import ActionProofDenied, InventoryDecisionProofBinding
from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublicationReviewDenied
from app.infrastructure_automation.kubernetes.inventory_review_confirmation import (
    InventoryReviewSnapshot,
    commit_inventory_approval_with_proof,
    observe_inventory_approval_snapshot,
)
from app.security.local_publication_ipc import peer_uid, read_frame, send_frame
from scripts.devcontainer.inventory_editor_reviewer_confirmation import (
    PendingReviewerRequest,
    observe_pending_review_expiry,
    pending_review_cutoff,
)

_BINDING_KEYS = {'checker_id', 'session_generation', 'request_event_id', 'expected_request'}
_FIELDS = _BINDING_KEYS | {'proof_handle'}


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
    after_commit: Callable[[Mapping[str, object]], None] | None = None,
) -> bool:
    """Consume one proof against installer-owned scope, without passwords, MFA or publishing."""
    if not _peer(connection, authentication_uid):
        return False
    status = 'refused'
    try:
        connection.settimeout(3)
        frame = read_frame(connection)
        checker = frame.get('checker_id')
        generation = frame.get('session_generation')
        event = frame.get('request_event_id')
        handle = frame.get('proof_handle')
        scoped = (
            type(checker) is int and checker == pending.checker_id
            and type(generation) is int and 0 < generation < 2**63
            and type(event) is int and event == pending.request_event_id
            and frame.get('expected_request') == pending.request_fingerprint
        )
        if scoped and set(frame) == _BINDING_KEYS | {'operation'} and frame['operation'] == 'observe-binding':
            assert type(checker) is int and type(generation) is int
            try:
                with database_app.app_context():
                    binding, expiry, snapshot = observe_inventory_approval_snapshot(
                        pending.intent, checker_id=checker, session_generation=generation,
                        request_event_id=pending.request_event_id, expected_request=pending.request_fingerprint,
                    )
                send_frame(connection, {'status': 'binding', 'digest': binding.intent_digest,
                                        'expires': int(expiry.timestamp()), 'fingerprint': snapshot.fingerprint,
                                        'control_planes': snapshot.control_planes, 'workers': snapshot.workers})
            except (OSError, SQLAlchemyError):
                try:
                    send_frame(connection, {'status': 'unknown'})
                except OSError:
                    pass
            return False
        if (
            set(frame) == _FIELDS and type(checker) is int and checker == pending.checker_id
            and type(generation) is int and 0 < generation < 2**63
            and type(event) is int and event == pending.request_event_id
            and frame['expected_request'] == pending.request_fingerprint
            and isinstance(handle, str) and re.fullmatch(r'[A-Za-z0-9_-]{43}', handle)
        ):
            try:
                with database_app.app_context():
                    decision = commit_inventory_approval_with_proof(
                        pending.intent, checker_id=checker, session_generation=generation,
                        request_event_id=pending.request_event_id, expected_request=pending.request_fingerprint,
                        proof_handle=handle,
                    )
            except (OSError, SQLAlchemyError):
                status = 'unknown'
            else:
                status = 'committed'
                if after_commit is not None:
                    try:
                        with database_app.app_context():
                            after_commit(decision)
                    except (OSError, ValueError, SQLAlchemyError):
                        # The proof and review already committed. Do not retry
                        # delivery or pretend the review did not happen.
                        database_app.logger.warning('Inventory review committed; publisher evidence not confirmed.')
    except (ActionProofDenied, InventoryPublicationReviewDenied, OSError, ValueError, RecursionError):
        pass
    try:
        connection.settimeout(3)
        send_frame(connection, {'status': status})
    except OSError:
        pass
    return status == 'committed'

def _identity(value: int) -> bool:
    return type(value) is int and 0 < value < 2**32 - 1


@contextmanager
def reviewer_decision_listener(
    directory: Path, *, reviewer_uid: int, authentication_gid: int,
) -> Iterator[socket.socket]:
    """Bind as the reviewer so the listening peer has the reviewer's kernel identity."""
    if (
        not _identity(reviewer_uid) or os.geteuid() != reviewer_uid
        or not _identity(authentication_gid) or not directory.is_absolute()
        or directory.resolve(strict=True) != directory
    ):
        raise ValueError('Protected decision socket directory is not qualified.')
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    name = 'decision.sock'
    identity = None
    try:
        info = os.fstat(fd)
        if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (reviewer_uid, authentication_gid, 0o2710):
            raise ValueError('Protected decision socket directory is not qualified.')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(f'/proc/self/fd/{fd}/{name}')
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            identity = (info.st_dev, info.st_ino)
            if not stat.S_ISSOCK(info.st_mode) or (info.st_uid, info.st_gid) != (reviewer_uid, authentication_gid):
                raise ValueError('Protected decision socket ownership is not qualified.')
            os.chmod(name, 0o660, dir_fd=fd)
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


def deliver_inventory_decision(
    directory: Path, *, reviewer_uid: int, authentication_uid: int, checker_id: int,
    session_generation: int, request_event_id: int, expected_request: str, proof_handle: str,
) -> None:
    """Authentication connects to an installer-selected path and checks its peer before transmission."""
    if (
        not _identity(authentication_uid) or authentication_uid == reviewer_uid
        or os.geteuid() != authentication_uid or not directory.is_absolute()
    ):
        raise ActionProofDenied('Authentication process identity refused.')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(3)
        channel.connect(str(directory / 'decision.sock'))
        send_inventory_decision(
            channel, reviewer_uid=reviewer_uid, checker_id=checker_id, session_generation=session_generation,
            request_event_id=request_event_id, expected_request=expected_request, proof_handle=proof_handle,
        )


def observe_pending_inventory_snapshot(
    directory: Path, *, reviewer_uid: int, authentication_uid: int, checker_id: int,
    session_generation: int, request_event_id: int, expected_request: str,
) -> tuple[InventoryDecisionProofBinding, datetime, InventoryReviewSnapshot]:
    """Obtain the bounded binding and display projection without approval."""
    if (
        not _identity(authentication_uid) or authentication_uid == reviewer_uid
        or os.geteuid() != authentication_uid or not directory.is_absolute()
    ):
        raise ActionProofDenied('Authentication process identity refused.')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.settimeout(3)
        channel.connect(str(directory / 'decision.sock'))
        if not _peer(channel, reviewer_uid):
            raise ActionProofDenied('Protected reviewer peer was not admitted.')
        try:
            send_frame(channel, {'operation': 'observe-binding', 'checker_id': checker_id,
                                 'session_generation': session_generation, 'request_event_id': request_event_id,
                                 'expected_request': expected_request})
            reply = read_frame(channel)
            if reply == {'status': 'refused'}:
                raise ActionProofDenied('Protected reviewer refused the binding.')
            expiry, digest = reply.get('expires'), reply.get('digest')
            fingerprint = reply.get('fingerprint')
            control_planes, workers = reply.get('control_planes'), reply.get('workers')
            if (
                set(reply) != {'status', 'digest', 'expires', 'fingerprint', 'control_planes', 'workers'}
                or reply['status'] != 'binding' or type(expiry) is not int
                or not isinstance(digest, str) or re.fullmatch(r'[a-f0-9]{64}', digest) is None
                or not isinstance(fingerprint, str) or re.fullmatch(r'[a-f0-9]{64}', fingerprint) is None
                or type(control_planes) is not int or type(workers) is not int
                or (control_planes, workers) != (1, 2)
            ):
                raise ValueError()
            expires = datetime.fromtimestamp(expiry, UTC)
        except (OSError, OverflowError, RecursionError, ValueError) as exc:
            if isinstance(exc, ActionProofDenied):
                raise
            raise OSError('Protected reviewer binding unavailable.') from None
    if expires <= datetime.now(UTC):
        raise ActionProofDenied('Protected reviewer binding expired.')
    return (InventoryDecisionProofBinding(checker_id, session_generation, digest), expires,
            InventoryReviewSnapshot(fingerprint, control_planes, workers))


def observe_pending_inventory_binding(
    directory: Path, *, reviewer_uid: int, authentication_uid: int, checker_id: int,
    session_generation: int, request_event_id: int, expected_request: str,
) -> tuple[InventoryDecisionProofBinding, datetime]:
    binding, expiry, _ = observe_pending_inventory_snapshot(
        directory, reviewer_uid=reviewer_uid, authentication_uid=authentication_uid, checker_id=checker_id,
        session_generation=session_generation, request_event_id=request_event_id, expected_request=expected_request,
    )
    return binding, expiry


def serve_pending_decision(
    *, directory: Path, reviewer_uid: int, authentication_uid: int, authentication_gid: int,
    database_app: Flask, pending: PendingReviewerRequest, stop_requested: Callable[[], bool],
    after_commit: Callable[[Mapping[str, object]], None] | None = None,
    defer_after_commit: bool = False,
) -> bool:
    """Serve one committed decision, for at most one short installer-owned window."""
    if not _identity(authentication_uid) or authentication_uid == reviewer_uid:
        raise ValueError('Distinct Authentication process identity required.')
    if defer_after_commit and after_commit is None:
        raise ValueError('Deferred canonical handoff requires the existing signer.')
    committed: list[Mapping[str, object]] = []
    consume = committed.append if defer_after_commit else after_commit
    cutoff = pending_review_cutoff(observe_pending_review_expiry(database_app, pending, now=datetime.now(UTC)))
    with reviewer_decision_listener(directory, reviewer_uid=reviewer_uid, authentication_gid=authentication_gid) as listener:
        listener.settimeout(0.5)
        while not stop_requested() and not cutoff():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            with connection:
                if stop_requested() or cutoff():
                    break
                if receive_inventory_decision(
                    connection, authentication_uid=authentication_uid, database_app=database_app, pending=pending,
                    after_commit=consume,
                ):
                    if not defer_after_commit:
                        return True
                    break
    if defer_after_commit and len(committed) == 1 and after_commit is not None:
        # The ACK has been sent and the reviewer decision socket is closed.
        # Only the independently qualified signer remains until maker readiness.
        try:
            with database_app.app_context():
                after_commit(committed[0])
        except (OSError, ValueError, SQLAlchemyError):
            database_app.logger.warning('Inventory review committed; deferred publisher evidence not confirmed.')
            return False
        return True
    return False
