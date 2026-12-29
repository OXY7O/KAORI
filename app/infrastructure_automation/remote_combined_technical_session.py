"""Worker-local combined result signature session, deliberately without transport.

The caller must independently obtain the operation-specific current authority
and native observations in a disposable worker. No live reader, material broker,
Runner launch or dispatch is registered by this candidate.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_result import build_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_stream import CombinedTechnicalReview
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_technical_result_binding import technical_targets_fingerprint
from app.infrastructure_automation.remote_technical_result_key import qualify_attempt_window
from app.infrastructure_automation.source import AutomationPilotDenied

_DIGEST = re.compile(r'[a-f0-9]{64}')
_TASK = re.compile(r'[A-Za-z0-9_-]{1,64}')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedWorkerAuthority:
    parameter_fingerprint: str
    task_id: str
    root_public_key: bytes
    receipt_wire: bytes
    reviewer_public_key: bytes
    reviewer_authority_ref: str


@dataclass(frozen=True, slots=True, repr=False)
class CombinedKeyOffer:
    public_key: bytes
    signature: bytes


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Combined technical worker session is unavailable or unqualified')


def _scope(binding: CombinedTechnicalResultBinding, task_id: str, not_before: datetime, not_after: datetime) -> dict:
    qualify_attempt_window(not_before, not_after, not_before)
    if (
        type(binding) is not CombinedTechnicalResultBinding
        or type(task_id) is not str
        or _TASK.fullmatch(task_id) is None
    ):
        raise _deny()
    return {
        'binding': binding.statement(),
        'task_id': task_id,
        'not_before': not_before.astimezone(UTC).isoformat(),
        'not_after': not_after.astimezone(UTC).isoformat(),
    }


def combined_key_offer_statement(
    binding: CombinedTechnicalResultBinding, task_id: str, public_key: bytes, not_before: datetime, not_after: datetime
) -> bytes:
    if type(public_key) is not bytes or len(public_key) != 32:
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_technical_key_offer.v1',
            **_scope(binding, task_id, not_before, not_after),
            'public_key': public_key.hex(),
        }
    )


def combined_start_statement(
    binding: CombinedTechnicalResultBinding,
    task_id: str,
    authority: CombinedWorkerAuthority,
    not_before: datetime,
    not_after: datetime,
) -> bytes:
    scope = _scope(binding, task_id, not_before, not_after)
    if (
        type(authority) is not CombinedWorkerAuthority
        or authority.parameter_fingerprint != scope['binding']['parameter_fingerprint']
        or authority.task_id != task_id
        or type(authority.root_public_key) is not bytes
        or len(authority.root_public_key) != 32
        or type(authority.reviewer_public_key) is not bytes
        or len(authority.reviewer_public_key) != 32
        or authority.root_public_key == authority.reviewer_public_key
        or type(authority.receipt_wire) is not bytes
        or not 0 < len(authority.receipt_wire) <= 16384
        or type(authority.reviewer_authority_ref) is not str
        or _DIGEST.fullmatch(authority.reviewer_authority_ref) is None
    ):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.combined_technical_start.v1',
            **scope,
            'result_key_receipt_fingerprint': sha256(authority.receipt_wire).hexdigest(),
            'root_public_key': authority.root_public_key.hex(),
            'reviewer_public_key': authority.reviewer_public_key.hex(),
            'reviewer_authority_ref': authority.reviewer_authority_ref,
        }
    )


class CombinedWorkerSession:
    """A single result key originates locally and is consumed on the first finish."""

    def __init__(
        self,
        binding: CombinedTechnicalResultBinding,
        targets: tuple[RemoteFactsTarget, ...],
        task_id: str,
        not_before: datetime,
        not_after: datetime,
    ):
        _scope(binding, task_id, not_before, not_after)
        if binding.targets_fingerprint != technical_targets_fingerprint(targets):
            raise _deny()
        self._binding = binding
        self._targets = targets
        self._task_id = task_id
        self._not_before = not_before
        self._not_after = not_after
        self._key: Ed25519PrivateKey | None = Ed25519PrivateKey.generate()
        public = self._key.public_key().public_bytes_raw()
        self._offer = CombinedKeyOffer(
            public, self._key.sign(combined_key_offer_statement(binding, task_id, public, not_before, not_after))
        )
        self._authority: CombinedWorkerAuthority | None = None
        self._fresh_start_used = False
        self._fresh_start_context = None
        self._fresh_start_proof = None
        self._fresh_confirmation = None
        self._fresh_reservation = None
        self._fresh_acceptance_used = False

    def offer(self) -> CombinedKeyOffer:
        return self._offer

    def respond_fresh_start(self, context, challenge, *, expected_authority, expected_attempt, now):
        """One-shot possession evidence; does not admit material or assign authority."""
        from app.infrastructure_automation.remote_combined_technical_start_proof import (
            CombinedFreshStartContext,
            CombinedFreshStartProof,
            fresh_start_response_statement,
        )

        if self._key is None or self._authority is not None or self._fresh_start_used:
            return None
        self._fresh_start_used = True
        try:
            if (
                type(context) is not CombinedFreshStartContext
                or context.binding != self._binding
                or context.reservation.task_id != self._task_id
                or context.offer != self._offer
                or context.offer_issued_at != self._not_before
                or context.attempt.consumed.expires_at != self._not_after
                or context.authority != expected_authority
                or context.attempt != expected_attempt
            ):
                raise _deny()
            statement = fresh_start_response_statement(context, challenge, now=now)
            self._fresh_start_context = context
            self._fresh_start_proof = CombinedFreshStartProof(challenge, self._key.sign(statement))
            return self._fresh_start_proof
        except Exception:
            self.discard()
            return None

    def accept_fresh_start(self, confirmation, *, reservation, expected_authority, expected_attempt, now):
        """Commit exact reviewer-confirmed current start; never accept legacy or replay."""
        from app.infrastructure_automation.remote_combined_technical_fresh_worker_wire import (
            verify_fresh_worker_confirmation,
        )
        from app.infrastructure_automation.remote_combined_technical_start_admission import CombinedFreshWorkerStart

        if (
            self._key is None
            or self._authority is not None
            or self._fresh_start_context is None
            or self._fresh_start_proof is None
        ):
            return False
        try:
            c = self._fresh_start_context
            start = CombinedFreshWorkerStart(c, self._fresh_start_proof)
            if (
                c.authority != expected_authority
                or c.attempt != expected_attempt
                or not verify_fresh_worker_confirmation(confirmation, start=start, reservation=reservation, now=now)
            ):
                raise _deny()
            self._receipt(start.authority, now)
            self._authority = start.authority
            self._fresh_confirmation = confirmation
            self._fresh_reservation = reservation
            return True
        except Exception:
            self.discard()
            return False

    def prove_fresh_acceptance(self, *, now):
        """A worker-local one-shot signature over the exact verified confirmation."""
        from app.infrastructure_automation.remote_combined_technical_fresh_worker_wire import (
            FreshWorkerAcceptance,
            fresh_worker_acceptance_statement,
        )
        from app.infrastructure_automation.remote_combined_technical_start_admission import CombinedFreshWorkerStart

        if (
            self._key is None
            or self._authority is None
            or self._fresh_confirmation is None
            or self._fresh_acceptance_used
        ):
            return None
        self._fresh_acceptance_used = True
        try:
            start = CombinedFreshWorkerStart(self._fresh_start_context, self._fresh_start_proof)
            if start.authority != self._authority:
                raise _deny()
            statement = fresh_worker_acceptance_statement(
                start, self._fresh_reservation, self._fresh_confirmation, accepted_at=now
            )
            return FreshWorkerAcceptance(now, self._key.sign(statement))
        except Exception:
            self.discard()
            return None

    def ready_for_native(
        self,
        *,
        binding: CombinedTechnicalResultBinding,
        targets: tuple[RemoteFactsTarget, ...],
        task_id: str,
        read_current: Callable[[], CombinedWorkerAuthority | None],
        now: datetime,
    ) -> bool:
        """Verify the exact accepted start without exposing the worker-local key."""
        try:
            current = read_current()
            return (
                self._key is not None
                and self._authority is not None
                and binding == self._binding
                and targets == self._targets
                and task_id == self._task_id
                and current == self._authority
                and current is not None
                and self._receipt(current, now) is not None
            )
        except Exception:
            return False

    def discard(self) -> None:
        """Consume local signer on any failed or abandoned collection."""
        self._key = None

    def _receipt(self, authority: CombinedWorkerAuthority, now: datetime):
        combined_start_statement(self._binding, self._task_id, authority, self._not_before, self._not_after)
        if authority.reviewer_public_key == self._offer.public_key:
            raise _deny()
        receipt = verify_combined_technical_key_receipt(
            authority.receipt_wire,
            binding=self._binding,
            root_key=Ed25519PublicKey.from_public_bytes(authority.root_public_key),
            not_before=self._not_before,
            not_after=self._not_after,
            now=now,
        )
        if receipt.result_key != self._offer.public_key or receipt.expires_at != self._not_after:
            raise _deny()
        return receipt

    def accept_start(
        self,
        statement: bytes,
        signature: bytes,
        *,
        read_current: Callable[[], CombinedWorkerAuthority | None],
        now: datetime,
    ) -> bool:
        if self._key is None or self._authority is not None or self._fresh_start_used:
            return False
        try:
            authority = read_current()
            if authority is None:
                raise _deny()
            expected = combined_start_statement(
                self._binding, self._task_id, authority, self._not_before, self._not_after
            )
            if (
                type(statement) is not bytes
                or statement != expected
                or type(signature) is not bytes
                or len(signature) != 64
            ):
                raise _deny()
            self._receipt(authority, now)
            Ed25519PublicKey.from_public_bytes(authority.reviewer_public_key).verify(signature, expected)
            if read_current() != authority:
                raise _deny()
            self._authority = authority
            return True
        except Exception:
            self._key = None
            return False

    def finish(
        self,
        review: CombinedTechnicalReview,
        *,
        read_current: Callable[[], CombinedWorkerAuthority | None],
        clock: Callable[[], datetime],
    ) -> bytes | None:
        key, self._key = self._key, None
        try:
            current = read_current()
            if key is None or self._authority is None or current != self._authority or current is None:
                return None
            now = clock()
            receipt = self._receipt(current, now)
            wire = build_combined_technical_handoff(
                review,
                binding=self._binding,
                targets=self._targets,
                sign=key.sign,
                verification_key=key.public_key(),
                issued_at=now,
                expires_at=receipt.expires_at,
            )
            if read_current() != current or self._receipt(current, clock()) != receipt:
                return None
            return wire
        except Exception:
            return None
