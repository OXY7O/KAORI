"""Bounded runtime of the independent development inventory approval receiver."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hmac import compare_digest
from json import loads
from pathlib import Path
from time import monotonic, sleep

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from flask import Flask
from sqlalchemy.exc import SQLAlchemyError

from app.infrastructure_automation.kubernetes.inventory_publication_handoff import (
    PublicationDispatch,
    PublicationIntent,
    PublisherScope,
)
from app.security.local_publication_ipc import peer_uid, send_frame
from scripts.devcontainer.inventory_editor_grant import (
    create_committed_pending_handoff,
    load_current_editor_review,
    observe_committed_pending_dispatch,
    observe_current_editor_review,
)
from scripts.devcontainer.inventory_editor_grant_ipc import (
    deliver_to_installer,
    installer_listener,
    receive_grant,
    serve_grants,
)
from scripts.devcontainer.inventory_editor_reviewer_confirmation import (
    PendingReviewerRequest,
    create_bound_reviewer_confirmation_app,
    observe_pending_review_expiry,
    pending_review_cutoff,
)
from scripts.devcontainer.inventory_editor_reviewer_credential import _protected_bytes
from scripts.devcontainer.inventory_editor_reviewer_identity import ReviewerBinding


def receiver_for_review(
    *,
    database_app: Flask,
    dispatch: PublicationDispatch,
    reviewer_id: int,
    expected_request_event_id: int,
    reviewer_uid: int,
    reviewer_gid: int,
    socket_directory: Path,
    inbox: Path,
    stop_requested: Callable[[], bool],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ticks: Callable[[], float] = monotonic,
) -> bool:
    """Serve one current approved review from the protected installer context.

    The launcher supplies a qualified database app and isolated directories.
    Nothing in this process uses a provider credential or starts publication.
    """
    def current(candidate: PublicationDispatch) -> tuple[PublicationIntent, int]:
        with database_app.app_context():
            return observe_current_editor_review(candidate, expected_request_event_id=expected_request_event_id)

    original, reviewer = current(dispatch)
    remaining = (original.expires - clock()).total_seconds()
    if original.dispatch != dispatch or reviewer != reviewer_id or reviewer_id == dispatch.actor or remaining <= 0:
        raise ValueError('No current independently approved review for receiver.')
    deadline = ticks() + min(remaining, 300)

    def stopping() -> bool:
        return stop_requested() or ticks() >= deadline or clock() >= original.expires

    def still_current(candidate: PublicationDispatch) -> tuple[PublicationIntent, int]:
        intent, live_reviewer = current(candidate)
        if (
            stopping()
            or intent.dispatch != original.dispatch
            or intent.operation != original.operation
            or intent.fingerprint != original.fingerprint
            or live_reviewer != reviewer_id
        ):
            raise ValueError('Original approval is no longer current.')
        return intent, live_reviewer

    if stopping():
        return False
    with installer_listener(socket_directory, reviewer_gid=reviewer_gid) as listener:
        return serve_grants(
            listener, dispatch=dispatch, reviewer_uid=reviewer_uid, reviewer_id=reviewer_id,
            directory=inbox, resolve=still_current, clock=clock, stop_requested=stopping,
        )


def receiver_for_pending_review(
    *,
    database_app: Flask,
    pending: PendingReviewerRequest,
    scope: PublisherScope,
    reviewer_uid: int,
    reviewer_gid: int,
    socket_directory: Path,
    inbox: Path,
    stop_requested: Callable[[], bool],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ticks: Callable[[], float] = monotonic,
) -> bool:
    """Listen before the decision to avoid a startup dependency on that decision."""
    if os.geteuid() != 0 or type(reviewer_uid) is not int or not 0 < reviewer_uid < 2**32 - 1 or (
        reviewer_uid in (scope.web_uid, scope.writer_uid)
    ):
        raise ValueError('Pending grant receiver identity refused.')
    cutoff = pending_review_cutoff(observe_pending_review_expiry(database_app, pending, now=clock()),
                                   clock=clock, ticks=ticks)

    def stopping() -> bool:
        return stop_requested() or cutoff()

    def current() -> tuple[PublicationIntent, int]:
        with database_app.app_context():
            return observe_committed_pending_dispatch(pending, scope=scope)

    if stopping():
        return False
    with installer_listener(socket_directory, reviewer_gid=reviewer_gid) as listener:
        listener.settimeout(0.5)
        while not stopping():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            with connection:
                if stopping():
                    return False
                try:
                    connection.settimeout(3)
                    if peer_uid(connection) != reviewer_uid:
                        raise ValueError('Unexpected pending reviewer peer.')
                    original, reviewer = current()
                    if reviewer != pending.checker_id or original.expires <= clock():
                        raise ValueError('Pending review is no longer eligible.')
                except (OSError, ValueError, SQLAlchemyError):
                    try:
                        send_frame(connection, {'status': 'refused'})
                    except OSError:
                        pass
                    continue

                def still_current(candidate: PublicationDispatch) -> tuple[PublicationIntent, int]:
                    try:
                        intent, actor = current()
                    except SQLAlchemyError:
                        raise ValueError('Committed inventory decision unavailable.') from None
                    if (
                        stopping() or intent.expires <= clock() or intent.dispatch != candidate
                        or intent.dispatch != original.dispatch or intent.fingerprint != original.fingerprint
                        or intent.operation != original.operation or actor != pending.checker_id
                    ):
                        raise ValueError('Committed inventory decision changed.')
                    return intent, actor

                if receive_grant(
                    connection, dispatch=original.dispatch, reviewer_uid=reviewer_uid,
                    reviewer_id=pending.checker_id, directory=inbox, resolve=still_current, clock=clock,
                ):
                    return True
    return False


def reviewer_for_review(
    *,
    database_app: Flask,
    custody: Path,
    binding: ReviewerBinding,
    dispatch: PublicationDispatch,
    installer_socket: Path,
) -> Flask:
    """Attach the protected DB app to the separate one-operation HTTP surface."""
    def resolve(candidate: PublicationDispatch) -> tuple[PublicationIntent, int]:
        with database_app.app_context():
            return load_current_editor_review(candidate)

    current, reviewer = resolve(dispatch)
    if current.dispatch != dispatch or reviewer != binding.reviewer_id:
        raise ValueError('No current review for the enrolled reviewer.')
    return create_bound_reviewer_confirmation_app(
        custody=custody, binding=binding, dispatch=dispatch,
        installer_socket=installer_socket, resolve_review=resolve,
    )



def await_canonical_maker_readiness(
    intent: PublicationIntent, reviewed_at: datetime, *,
    restored: Callable[[], datetime | None], observe: Callable[[datetime, datetime], bool],
    stopping: Callable[[], bool], clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    pause: Callable[[float], None] = sleep,
) -> bool:
    """Wait for one installer-qualified normal ingress and actual fresh maker activity.

    This bounds issuance by the existing review and authenticated checker age,
    not by a newly created or renewed authorization. The signer remains the
    already admitted reviewer; no web or provider credential is exposed.
    """
    if reviewed_at.tzinfo != UTC or intent.expires.tzinfo != UTC:
        return False
    deadline = min(intent.expires, reviewed_at + timedelta(minutes=5))
    while not stopping():
        now = clock()
        if now.tzinfo != UTC or not reviewed_at <= now < deadline:
            return False
        ready_at = restored()
        if ready_at is not None:
            if ready_at.tzinfo != UTC or not reviewed_at <= ready_at <= now:
                return False
            if observe(ready_at, now):
                return True
        pause(min(1.0, (deadline - now).total_seconds()))
    return False


def observe_canonical_maker_activity(maker_id: int, restored_at: datetime, now: datetime) -> bool:
    """Use existing reviewer read privileges; never refresh or manufacture a session."""
    from sqlalchemy import text

    from app.access.authentication.admission import session_admission_reason
    from app.access.authentication.mfa.service import has_recent_kaori_admission
    from app.access.authentication.session_lifecycle import SessionDeadlines, read_session_policy, session_deadlines
    from app.extensions.db import db
    from app.models.user import User

    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise ValueError('Maker readiness requires a clean observation transaction.')
    try:
        session.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY'))
        maker = session.get(User, maker_id, populate_existing=True)
        if (maker is None or maker.id != maker_id or maker.deleted_at is not None
                or not maker.auth_session_version or not maker.auth_session_activity_at
                or session_admission_reason(maker, source=maker.auth_source) is not None
                or not has_recent_kaori_admission(maker, now=now)
                or not isinstance(session_deadlines(maker, read_session_policy(), now), SessionDeadlines)):
            return False
        activity = maker.auth_session_activity_at
        if activity.tzinfo is None:
            activity = activity.replace(tzinfo=UTC)
        return restored_at <= activity <= now
    finally:
        session.rollback()


def pending_publication_handoff(
    *,
    pending: PendingReviewerRequest,
    scope: PublisherScope,
    project: str,
    signer_custody: Path,
    installer_socket: Path,
    await_maker: Callable[[PublicationIntent, datetime], bool] | None = None,
) -> Callable[[Mapping[str, object]], None]:
    """Use only prequalified, independently installed signer custody."""
    binding = ReviewerBinding(project, scope.cluster, scope.connection, pending.checker_id)
    expected = {'schema': 'kaori.inventory.editor_reviewer_binding.v1', **asdict(binding)}
    record = loads(_protected_bytes(signer_custody, 'binding.json'))
    if (
        type(record) is not dict or record.keys() != expected.keys()
        or any(type(record[k]) is not type(value) or record[k] != value for k, value in expected.items())
        or not installer_socket.is_absolute()
    ):
        raise ValueError('Pending publication signer binding is not qualified.')
    key = load_pem_private_key(_protected_bytes(signer_custody, 'root.key'), password=None)
    pin = _protected_bytes(signer_custody, 'root.pub').strip()
    if not isinstance(key, Ed25519PrivateKey) or not compare_digest(
        key.public_key().public_bytes_raw().hex().encode('ascii'), pin,
    ):
        raise ValueError('Pending publication signer pin is not qualified.')
    return create_committed_pending_handoff(
        pending, protected_scope=scope, sign=key.sign,
        deliver=lambda grant: deliver_to_installer(installer_socket, grant), await_maker=await_maker,
    )
