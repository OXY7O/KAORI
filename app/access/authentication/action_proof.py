"""Non-committing storage for already-verified Authentication action proof.

These functions are not identity verification or authorization entry points. A
trusted Authentication caller supplies the verified actor/session and canonical
intent after reauthentication; the domain rechecks its own decision authority.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from sqlalchemy import insert, select, update

from app.access.authentication.admission import session_admission_reason
from app.access.authentication.session_lifecycle import SessionDeadlines, read_session_policy, session_deadlines
from app.extensions.db import db
from app.models.authentication_action_proof import AuthenticationActionProof
from app.models.user import User

_PURPOSE = 'inventory_review_decision'
_MAX_AGE = timedelta(minutes=5)


class ActionProofDenied(ValueError):
    """No usable proof for the authenticated session and exact decision."""


@dataclass(frozen=True, slots=True)
class InventoryDecisionProofBinding:
    actor_id: int
    session_generation: int
    intent_digest: str


def _lock_session(binding: InventoryDecisionProofBinding, now: datetime) -> SessionDeadlines:
    if (
        db.engine.dialect.name != 'postgresql'
        or not db.session().in_transaction()
        or type(binding.actor_id) is not int
        or not 0 < binding.actor_id < 2**31
        or type(binding.session_generation) is not int
        or not 0 < binding.session_generation < 2**63
        or not isinstance(binding.intent_digest, str)
        or re.fullmatch('[0-9a-f]{64}', binding.intent_digest) is None
        or not isinstance(now, datetime)
        or now.utcoffset() != timedelta(0)
    ):
        raise ActionProofDenied('Inventory decision proof unavailable.')
    user = db.session.execute(
        select(User)
        .where(User.id == binding.actor_id, User.auth_session_version == binding.session_generation)
        .with_for_update(of=User)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if user is None or user.auth_source != 'database' or session_admission_reason(user, source='database'):
        raise ActionProofDenied('Inventory decision proof unavailable.')
    deadlines = session_deadlines(user, read_session_policy(), now)
    if not isinstance(deadlines, SessionDeadlines):
        raise ActionProofDenied('Inventory decision proof unavailable.')
    return deadlines


def _digest(token: str) -> str:
    if not isinstance(token, str) or re.fullmatch('[A-Za-z0-9_-]{43}', token) is None:
        raise ActionProofDenied('Inventory decision proof unavailable.')
    return sha256(token.encode('ascii')).hexdigest()


def stage_verified_inventory_decision_proof(
    binding: InventoryDecisionProofBinding, *, now: datetime, action_expires_at: datetime,
) -> str:
    """Store proof after a trusted caller verifies identity; return handle only after caller commit."""
    deadlines = _lock_session(binding, now)
    if not isinstance(action_expires_at, datetime) or action_expires_at.utcoffset() != timedelta(0):
        raise ActionProofDenied('Inventory decision proof unavailable.')
    expires_at = min(action_expires_at, deadlines.idle, deadlines.absolute, now + _MAX_AGE)
    if expires_at <= now:
        raise ActionProofDenied('Inventory decision proof unavailable.')
    token = secrets.token_urlsafe(32)
    db.session.execute(insert(AuthenticationActionProof).values(
        token_digest=_digest(token), user_id=binding.actor_id,
        session_generation=binding.session_generation, purpose=_PURPOSE,
        intent_digest=binding.intent_digest, issued_at=now, expires_at=expires_at,
    ))
    return token


def _stage_terminal(
    binding: InventoryDecisionProofBinding, token: str, *, now: datetime, cancel: bool,
) -> None:
    digest = _digest(token)
    _lock_session(binding, now)
    proof = AuthenticationActionProof
    result = db.session.execute(
        update(proof)
        .where(
            proof.token_digest == digest, proof.user_id == binding.actor_id,
            proof.session_generation == binding.session_generation, proof.purpose == _PURPOSE,
            proof.intent_digest == binding.intent_digest, proof.issued_at <= now, proof.expires_at > now,
            proof.consumed_at.is_(None), proof.cancelled_at.is_(None),
        )
        .values(**({'cancelled_at': now} if cancel else {'consumed_at': now}))
        .returning(proof.token_digest)
    ).scalar_one_or_none()
    if result is None:
        raise ActionProofDenied('Inventory decision proof unavailable.')


def stage_consume_inventory_decision_proof(
    binding: InventoryDecisionProofBinding, token: str, *, now: datetime,
) -> None:
    """Stage consumption in the same transaction as the caller's exact decision."""
    _stage_terminal(binding, token, now=now, cancel=False)


def stage_cancel_inventory_decision_proof(
    binding: InventoryDecisionProofBinding, token: str, *, now: datetime,
) -> None:
    """Stage same-session cancellation; committed consumption and cancellation are exclusive."""
    _stage_terminal(binding, token, now=now, cancel=True)
