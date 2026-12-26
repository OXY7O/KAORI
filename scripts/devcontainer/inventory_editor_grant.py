"""Build a short-lived Publish grant inside an independent reviewer service."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import text

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.kubernetes.editor_inventory_publish_authority import (
    editor_publication_binding,
    editor_publication_grant_name,
    verify_editor_publication_grant,
)
from app.infrastructure_automation.kubernetes.inventory_publication_handoff import (
    PublicationDispatch,
    PublicationIntent,
    PublisherScope,
)

if TYPE_CHECKING:
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

def issue_editor_grant(
    *,
    current: Callable[[], tuple[PublicationIntent, int]],
    authenticated_reviewer: int,
    authenticated_at: datetime,
    confirm: Callable[[str], bool],
    sign: Callable[[bytes], bytes],
    clock: Callable[[], datetime],
) -> bytes:
    """Issue only from trusted reviewer authentication and a live independently resolved DB approval.

    The enclosing service owns reviewer authentication, the protected signer and
    confirmation. This function is not a Flask route and does not write OpenBao.
    """

    def eligible(intent: PublicationIntent, reviewer: int, now: datetime) -> bool:
        try:
            return (
                all(
                    type(n) is int and 0 < n < 2**63
                    for n in (
                        reviewer,
                        authenticated_reviewer,
                        intent.actor,
                        intent.connection,
                        intent.dispatch.scope.provider_id,
                        intent.review_event,
                    )
                )
                and reviewer == authenticated_reviewer != intent.actor
                and now.tzinfo == authenticated_at.tzinfo == intent.expires.tzinfo == UTC
                and timedelta(0) <= now - authenticated_at < timedelta(minutes=5)
                and now < intent.expires
                and str(UUID(intent.cluster)) == intent.cluster
                and str(UUID(intent.operation)) == intent.operation
                and re.fullmatch(r'[a-f0-9]{64}', intent.fingerprint) is not None
            )
        except (AttributeError, TypeError, ValueError):
            return False

    original, reviewer = current()
    initial = clock()
    if not eligible(original, reviewer, initial):
        raise ValueError('No current independently authenticated inventory reviewer.')
    binding = editor_publication_binding(original)
    if (
        confirm(
            f'Publish reviewed inventory {original.review_event}; connection {original.connection}; '
            f'provider {original.dispatch.scope.provider_id}; cluster {original.cluster}; '
            f'operator {original.actor}; fingerprint {original.fingerprint}. No execution.'
        )
        is not True
    ):
        raise ValueError('Inventory publication not confirmed.')

    candidate, live_reviewer = current()
    issued = clock()
    if (
        issued < initial
        or reviewer != live_reviewer
        or not eligible(candidate, live_reviewer, issued)
        or editor_publication_binding(candidate) != binding
    ):
        raise ValueError('Inventory review changed or expired during confirmation.')
    payload = {
        **binding,
        'issued_at': issued.isoformat(),
        'expires_at': min(original.expires, candidate.expires, issued + timedelta(minutes=2)).isoformat(),
    }
    if datetime.fromisoformat(payload['expires_at']) <= issued:
        raise ValueError('Inventory review expired during confirmation.')
    signature = sign(canonical_statement(payload))
    if type(signature) is not bytes or len(signature) != 64:
        raise ValueError('Independent inventory signer refused.')
    return canonical_statement({'payload': payload, 'signature': signature.hex()})


def load_current_editor_review(
    dispatch: PublicationDispatch, *, expected_request_event_id: int | None = None,
) -> tuple[PublicationIntent, int]:
    """Resolve the independently reviewed DB snapshot; no provider call or write."""
    from app.infrastructure_automation.kubernetes.inventory_publication_audit import load_inventory_publication_approval
    from app.infrastructure_automation.kubernetes.inventory_store import reference_for_inventory_review
    from scripts.inventory_native_publish import resolve_operation

    approved, store = resolve_operation(dispatch)
    try:
        reference = reference_for_inventory_review(store)
        if reference.fingerprint != approved.fingerprint:
            raise ValueError('Current inventory fingerprint changed.')
        _, review = load_inventory_publication_approval(
            reference,
            requester_id=approved.actor,
            expected_review_id=approved.review_event,
            expected_request_event_id=expected_request_event_id,
            now=datetime.now(UTC),
        )
        return approved, review.reviewer_id
    finally:
        db.session.rollback()


def observe_current_editor_review(
    dispatch: PublicationDispatch, *, expected_request_event_id: int,
) -> tuple[PublicationIntent, int]:
    """Recheck the installer-bound decision and topology without write grants."""
    from app.infrastructure_automation.kubernetes.inventory_publication_audit import (
        observe_committed_inventory_approval,
    )
    from app.infrastructure_automation.kubernetes.inventory_store import reference_for_inventory_observation
    from scripts.inventory_native_publish import resolve_operation_snapshot

    session = db.session()
    if (
        type(expected_request_event_id) is not int
        or not 0 < expected_request_event_id < dispatch.review_event
        or session.in_transaction()
        or session.new
        or session.dirty
        or session.deleted
        or db.engine.dialect.name != 'postgresql'
    ):
        raise ValueError('Protected inventory observation requires a clean snapshot and exact request.')
    try:
        session.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY'))
        approved, store = resolve_operation_snapshot(dispatch, now=datetime.now(UTC))
        reference = reference_for_inventory_observation(store)
        if reference.fingerprint != approved.fingerprint:
            raise ValueError('Current inventory fingerprint changed.')
        _, review = observe_committed_inventory_approval(
            reference, requester_id=approved.actor, expected_review_id=approved.review_event,
            expected_request_event_id=expected_request_event_id, now=datetime.now(UTC),
        )
        return approved, review.reviewer_id
    finally:
        session.rollback()


def resolve_committed_editor_review(
    decision: Mapping[str, object],
    *,
    protected_scope: PublisherScope,
    authenticated_reviewer: int,
    observe: bool = False,
) -> PublicationIntent:
    """Resolve a committed checker decision inside the protected reviewer service.

    The decision supplies correlation only. The operator, reviewer, snapshot,
    currentness and scope must agree with the authoritative readback. This
    helper never issues a grant or dispatches a write.
    """
    actor = decision.get('requester_id')
    reviewer = decision.get('reviewer_id')
    request_event = decision.get('request_event_id')
    review_event = decision.get('review_event_id')
    fingerprint = decision.get('inventory_fingerprint')
    if (
        type(actor) is not int
        or not 0 < actor < 2**63
        or type(reviewer) is not int
        or type(authenticated_reviewer) is not int
        or not 0 < reviewer < 2**63
        or reviewer != authenticated_reviewer
        or reviewer == actor
        or type(request_event) is not int
        or type(review_event) is not int
        or not 0 < request_event < review_event < 2**63
        or not isinstance(fingerprint, str)
        or re.fullmatch(r'[a-f0-9]{64}', fingerprint) is None
        or decision.get('state') != 'reviewed'
        or decision.get('publication_authorized') is not False
        or decision.get('execution_authorized') is not False
    ):
        raise ValueError('Committed inventory review decision is not eligible for handoff.')

    dispatch = PublicationDispatch(protected_scope, actor, review_event)
    resolve = observe_current_editor_review if observe else load_current_editor_review
    current, current_reviewer = resolve(dispatch, expected_request_event_id=request_event)
    if current.dispatch != dispatch or current_reviewer != reviewer or current.fingerprint != fingerprint:
        raise ValueError('Committed inventory review no longer matches the authorized snapshot.')
    return current


def create_committed_pending_handoff(
    pending: PendingReviewerRequest,
    *,
    protected_scope: PublisherScope,
    sign: Callable[[bytes], bytes],
    deliver: Callable[[bytes], None],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    await_maker: Callable[[PublicationIntent, datetime], bool] | None = None,
) -> Callable[[Mapping[str, object]], None]:
    """Attach to the one committed proof; canonical grant waits for maker readiness."""
    intent = pending.intent
    if (intent.connection_id, intent.provider_id, intent.cluster_id, intent.mount) != (
        protected_scope.connection, protected_scope.provider_id, protected_scope.cluster, 'kaori-automation',
    ):
        raise ValueError('Pending review does not match the protected publisher scope.')

    invoked = False

    def after_commit(decision: Mapping[str, object]) -> None:
        nonlocal invoked
        if invoked:
            raise ValueError('Committed inventory decision handoff is one-shot.')
        invoked = True
        if (
            decision.get('requester_id') != pending.maker_id
            or decision.get('request_event_id') != pending.request_event_id
            or decision.get('request_fingerprint') != pending.request_fingerprint
            or type(decision.get('reviewed_at')) is not str
        ):
            raise ValueError('Committed decision differs from the protected pending request.')
        reviewed_at = datetime.fromisoformat(decision['reviewed_at'])

        def current() -> tuple[PublicationIntent, int]:
            return resolve_committed_editor_review(
                decision, protected_scope=protected_scope, authenticated_reviewer=pending.checker_id, observe=True,
            ), pending.checker_id

        if await_maker is not None:
            original, reviewer = current()
            if reviewer != pending.checker_id or await_maker(original, reviewed_at) is not True:
                raise ValueError('Maker not ready within the committed review window.')
            observed, observed_reviewer = current()
            # The writer derives a sliding five-minute observation deadline;
            # that timestamp is not the immutable inventory binding.
            if (observed_reviewer != reviewer
                    or editor_publication_binding(observed) != editor_publication_binding(original)):
                raise ValueError('Committed snapshot changed while awaiting the maker.')

        grant = issue_editor_grant(
            current=current,
            authenticated_reviewer=pending.checker_id,
            authenticated_at=reviewed_at,
            # This callback is reachable only after the explicit one-time checker
            # decision commits. It must not require a second human confirmation.
            confirm=lambda _: True,
            sign=sign,
            clock=clock,
        )
        deliver(grant)

    return after_commit


def observe_committed_pending_dispatch(
    pending: PendingReviewerRequest, *, scope: PublisherScope,
) -> tuple[PublicationIntent, int]:
    """Find the committed candidate by the installer-owned request, never by a grant frame."""
    from app.infrastructure_automation.kubernetes.inventory_publication_audit import _REVIEWED, _latest

    source = pending.intent
    if (source.connection_id, source.provider_id, source.cluster_id, source.mount) != (
        scope.connection, scope.provider_id, scope.cluster, 'kaori-automation',
    ):
        raise ValueError('Pending review does not match the installed publisher scope.')
    session = db.session()
    if session.in_transaction() or session.new or session.dirty or session.deleted:
        raise ValueError('Pending receiver requires a clean observation transaction.')
    try:
        session.execute(text('SET TRANSACTION READ ONLY'))
        latest = _latest(scope.connection, lock=False)
        record = latest.metadata_json if latest is not None else None
        if (
            latest is None or latest.action != _REVIEWED or latest.actor_user_id != pending.checker_id
            or not isinstance(record, dict) or record.get('request_event_id') != pending.request_event_id
            or record.get('request_fingerprint') != pending.request_fingerprint
            or record.get('requester_id') != pending.maker_id or record.get('reviewer_id') != pending.checker_id
        ):
            raise ValueError('No committed decision for this pending inventory review.')
        dispatch = PublicationDispatch(scope, pending.maker_id, latest.id)
    finally:
        session.rollback()
    # Re-resolve the exact event and topology in a new consistent snapshot; a
    # changed latest review cannot adopt the earlier event ID.
    return observe_current_editor_review(dispatch, expected_request_event_id=pending.request_event_id)


def stage_editor_grant(directory: Path, intent: PublicationIntent, grant: bytes, *, now: datetime) -> None:
    """Deliver one verified grant from the installer side, never from the editor."""
    if os.geteuid() != 0:
        raise ValueError('Protected grant delivery requires the independent installer.')
    name = editor_publication_grant_name(intent)
    temporary = '.grant-' + uuid4().hex
    try:
        parent = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    except OSError:
        raise ValueError('Protected writer inbox unavailable.') from None
    created = False
    try:
        info = os.fstat(parent)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('Writer inbox ownership or mode refused.')
        pin_fd = os.open(
            'editor-publish-reviewer.pub',
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=parent,
        )
        with os.fdopen(pin_fd, 'rb') as reader:
            pin_info = os.fstat(reader.fileno())
            if pin_info.st_uid != 0 or not stat.S_ISREG(pin_info.st_mode) or pin_info.st_mode & 0o022:
                raise ValueError('Reviewer pin ownership or mode refused.')
            pin = reader.read(129)
        if verify_editor_publication_grant(intent, raw=grant, pin=pin, now=now) is None:
            raise ValueError('Grant did not match the pinned reviewer and current inventory.')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        created = True
        with os.fdopen(fd, 'wb') as writer:
            writer.write(grant)
            writer.flush()
            os.fchmod(writer.fileno(), 0o444)
            os.fsync(writer.fileno())
        os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
        os.fsync(parent)
    except OSError:
        raise ValueError('Grant delivery refused; preserve existing writer evidence.') from None
    finally:
        try:
            if created:
                os.unlink(temporary, dir_fd=parent)
        finally:
            os.close(parent)


def issue_and_stage_editor_grant(
    dispatch: PublicationDispatch,
    *,
    directory: Path,
    authenticated_reviewer: int,
    authenticated_at: datetime,
    confirm: Callable[[str], bool],
    sign: Callable[[bytes], bytes],
    clock: Callable[[], datetime],
) -> None:
    """Issue and deliver from the independent service, with no grant returned to the editor."""

    def current() -> tuple[PublicationIntent, int]:
        return load_current_editor_review(dispatch)

    grant = issue_editor_grant(
        current=current,
        authenticated_reviewer=authenticated_reviewer,
        authenticated_at=authenticated_at,
        confirm=confirm,
        sign=sign,
        clock=clock,
    )
    approved, reviewer = current()
    if reviewer != authenticated_reviewer:
        raise ValueError('Reviewer changed before grant delivery.')
    stage_editor_grant(directory, approved, grant, now=clock())
