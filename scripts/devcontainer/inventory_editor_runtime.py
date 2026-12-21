"""Bounded runtime of the independent development inventory approval receiver."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from flask import Flask

from app.infrastructure_automation.kubernetes.inventory_publication_handoff import (
    PublicationDispatch,
    PublicationIntent,
)
from scripts.devcontainer.inventory_editor_grant import load_current_editor_review, observe_current_editor_review
from scripts.devcontainer.inventory_editor_grant_ipc import installer_listener, serve_grants
from scripts.devcontainer.inventory_editor_reviewer_confirmation import create_bound_reviewer_confirmation_app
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
