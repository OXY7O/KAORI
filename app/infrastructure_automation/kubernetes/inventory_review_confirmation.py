"""Protected caller transaction for proof-bound Inventory Review approval.

Not an HTTP handler, identity verifier, or publisher. Only an independently
authenticated checker boundary may call this service.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, TypedDict

from app.access.authentication.action_proof import (
    ActionProofDenied,
    InventoryDecisionProofBinding,
    stage_consume_inventory_decision_proof,
    stage_verified_inventory_decision_proof,
)
from app.access.authentication.login_protection import shared_identity_budget
from app.access.authentication.mfa.service import (
    _lock_mfa_user,
    require_personal_factor_assurance,
    stage_admin_totp_assurance,
)
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.kubernetes import inventory_publication_audit as audit
from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublicationReviewDenied
from app.infrastructure_automation.kubernetes.inventory_store import (
    LocalInventoryStoreIntent,
    reference_and_topology_for_inventory_review,
)
from app.infrastructure_automation.security_review import (
    begin_security_review_transaction,
    local_security_review_enabled,
)
from app.models.user import User
from app.security.inventory_reviewer_locks import uses_authentication_lock_boundary, uses_reviewer_lock_boundary

CANONICAL_REVIEW_AUTHORITY = 'kaori.inventory.canonical_review_authority'


class CanonicalReviewIdentity(TypedDict):
    checker_id: int
    session_generation: int
    request_event_id: int
    expected_request: str


@dataclass(frozen=True, slots=True)
class InventoryReviewSnapshot:
    fingerprint: str
    control_planes: int
    workers: int


def _inventory_approval_context(
    intent: LocalInventoryStoreIntent,
    *,
    checker_id: int,
    session_generation: int,
    request_event_id: int,
    expected_request: str,
    include_snapshot: bool,
) -> tuple[InventoryDecisionProofBinding, datetime, InventoryReviewSnapshot | None]:
    """Derive scope from the current, locked pending event and canonical snapshot."""
    if type(request_event_id) is not int or not 0 < request_event_id < 2**63:
        raise InventoryPublicationReviewDenied('The reviewed request is no longer current.')
    event = audit._latest(intent.connection_id)
    if event is None or event.id != request_event_id:
        raise InventoryPublicationReviewDenied('The reviewed request is no longer current.')
    pending = audit.pending_inventory_review_inputs(
        intent.connection_id,
        viewer_id=checker_id,
        expected_event_id=request_event_id,
    )
    if pending != (intent.pod_cidr, intent.service_cidr, expected_request):
        raise InventoryPublicationReviewDenied('The reviewed request is no longer current.')
    snapshot = None
    if include_snapshot:
        reference, control_planes, workers = reference_and_topology_for_inventory_review(intent)
        snapshot = InventoryReviewSnapshot(reference.fingerprint, control_planes, workers)
    else:
        reference = audit.reference_for_inventory_review(intent)
    record = event.metadata_json or {}
    if record.get('inventory_fingerprint') != reference.fingerprint:
        raise InventoryPublicationReviewDenied('The reviewed inventory is no longer current.')
    expires = audit._utc(record.get('expires_at'))
    payload: dict[str, object] = {
        'purpose': 'kaori.inventory_review_decision.v1',
        'action': 'approve',
        'connection': reference.connection_id,
        'provider': reference.provider_id,
        'provider_key': reference.provider_key,
        'cluster': reference.cluster_id,
        'mount': reference.mount,
        'request_event': request_event_id,
        'request_fingerprint': expected_request,
        'snapshot_fingerprint': reference.fingerprint,
    }
    digest = sha256(canonical_statement(payload)).hexdigest()
    return InventoryDecisionProofBinding(checker_id, session_generation, digest), expires, snapshot


def inventory_approval_proof_binding(
    intent: LocalInventoryStoreIntent,
    *,
    checker_id: int,
    session_generation: int,
    request_event_id: int,
    expected_request: str,
) -> tuple[InventoryDecisionProofBinding, datetime]:
    binding, expiry, _ = _inventory_approval_context(
        intent,
        checker_id=checker_id,
        session_generation=session_generation,
        request_event_id=request_event_id,
        expected_request=expected_request,
        include_snapshot=False,
    )
    return binding, expiry


def observe_inventory_approval_snapshot(
    intent: LocalInventoryStoreIntent,
    *,
    checker_id: int,
    session_generation: int,
    request_event_id: int,
    expected_request: str,
) -> tuple[InventoryDecisionProofBinding, datetime, InventoryReviewSnapshot]:
    """Return the canonical display projection under the same locked review observation."""
    if not uses_reviewer_lock_boundary():
        raise ActionProofDenied('Protected reviewer database is required.')
    try:
        begin_security_review_transaction()
        binding, expiry, snapshot = _inventory_approval_context(
            intent,
            checker_id=checker_id,
            session_generation=session_generation,
            request_event_id=request_event_id,
            expected_request=expected_request,
            include_snapshot=True,
        )
        assert snapshot is not None
        return binding, expiry, snapshot
    finally:
        db.session.rollback()


def observe_inventory_approval_binding(
    intent: LocalInventoryStoreIntent,
    *,
    checker_id: int,
    session_generation: int,
    request_event_id: int,
    expected_request: str,
) -> tuple[InventoryDecisionProofBinding, datetime]:
    """Lock and resolve the exact pending event, without approving or issuing a proof."""
    if not uses_reviewer_lock_boundary():
        raise ActionProofDenied('Protected reviewer database is required.')
    try:
        begin_security_review_transaction()
        return inventory_approval_proof_binding(
            intent,
            checker_id=checker_id,
            session_generation=session_generation,
            request_event_id=request_event_id,
            expected_request=expected_request,
        )
    finally:
        db.session.rollback()


def commit_inventory_approval_with_proof(
    intent: LocalInventoryStoreIntent,
    *,
    checker_id: int,
    session_generation: int,
    request_event_id: int,
    expected_request: str,
    proof_handle: str,
) -> dict[str, Any]:
    """Re-resolve the action, then commit proof consumption and decision together."""
    committed = False
    try:
        begin_security_review_transaction()
        binding, _ = inventory_approval_proof_binding(
            intent,
            checker_id=checker_id,
            session_generation=session_generation,
            request_event_id=request_event_id,
            expected_request=expected_request,
        )
        stage_consume_inventory_decision_proof(binding, proof_handle, now=datetime.now(UTC))
        decision = audit._stage_inventory_review_decision(
            intent,
            actor_id=checker_id,
            expected_request=expected_request,
            expected_request_event_id=request_event_id,
        )
        db.session.commit()
        committed = True
        return decision
    finally:
        if not committed:
            db.session.rollback()


def confirm_inventory_approval_identity(
    intent: LocalInventoryStoreIntent,
    *,
    checker_id: int,
    session_generation: int,
    request_event_id: int,
    expected_request: str,
    password: str,
    totp_code: str,
    observe_binding: Callable[..., tuple[InventoryDecisionProofBinding, datetime]] | None = None,
    expected_observation: tuple[InventoryDecisionProofBinding, datetime] | None = None,
) -> str:
    """Confirm one admitted checker without changing the login or deciding the review.

    This is for a protected boundary that already verified the originating
    session and CSRF. Do not mount it on the mutable editor web application.
    """
    arguments = CanonicalReviewIdentity(
        checker_id=checker_id,
        session_generation=session_generation,
        request_event_id=request_event_id,
        expected_request=expected_request,
    )

    def check_budget() -> User:
        actor = db.session.get(User, checker_id)
        if actor is None or actor.auth_source != 'database' or actor.is_super_admin is not True:
            raise ActionProofDenied('Inventory identity confirmation unavailable.')
        # Independent of the login lockout policy; unavailable storage denies.
        if shared_identity_budget(actor.username):
            raise ActionProofDenied('Inventory identity confirmation unavailable.')
        return actor

    committed = False
    try:
        dedicated = uses_authentication_lock_boundary()
        if dedicated != (observe_binding is not None) or (dedicated and expected_observation is not None):
            raise ActionProofDenied('Protected confirmation boundary unavailable.')
        if observe_binding is not None:
            if not local_security_review_enabled() or db.session().in_transaction():
                raise ActionProofDenied('Protected confirmation boundary unavailable.')
            check_budget()
            db.session.rollback()
            # Never hold Authentication row/advisory locks while awaiting
            # the Reviewer. Review resolves the same binding at consumption.
            binding, expiry = observe_binding(**arguments)
            if binding.actor_id != checker_id or binding.session_generation != session_generation:
                raise ActionProofDenied('Inventory identity confirmation unavailable.')
            begin_security_review_transaction()
            actor = db.session.get(User, checker_id)
            if actor is None or actor.auth_source != 'database' or actor.is_super_admin is not True:
                raise ActionProofDenied('Inventory identity confirmation unavailable.')
            actor = _lock_mfa_user(actor, session_generation, authenticated=True)
        else:
            begin_security_review_transaction()
            actor = _lock_mfa_user(check_budget(), session_generation, authenticated=True)
            binding, expiry = inventory_approval_proof_binding(intent, **arguments)
            if expected_observation is not None:
                observed, observed_expiry = expected_observation
                # Existing IPC transports expiry as whole UTC seconds. It may
                # only shorten the canonical deadline by its rounding bound.
                if (
                    observed != binding
                    or not isinstance(observed_expiry, datetime)
                    or observed_expiry.utcoffset() != timedelta(0)
                    or not timedelta(0) <= expiry - observed_expiry < timedelta(seconds=1)
                ):
                    raise ActionProofDenied('Protected reviewer observation changed.')
                expiry = observed_expiry
        now = datetime.now(UTC)
        require_personal_factor_assurance(actor, password, now=now, strict_primary=True)
        stage_admin_totp_assurance(actor, totp_code)
        token = stage_verified_inventory_decision_proof(binding, now=now, action_expires_at=expiry)
        db.session.commit()
        committed = True
        return token
    finally:
        if not committed:
            db.session.rollback()


@dataclass(frozen=True, slots=True)
class CanonicalInventoryReviewAuthority:
    """One installer-bound request on the immutable canonical Authentication app.

    The separately qualified Reviewer observes and commits through existing
    IPC callbacks; neither browser fields nor a canonical web session alone
    grant approval. The installer is responsible for peer and mount custody.
    """

    intent: LocalInventoryStoreIntent
    checker_id: int
    request_event_id: int
    request_fingerprint: str
    observe_snapshot: Callable[..., tuple[InventoryDecisionProofBinding, datetime, InventoryReviewSnapshot]]
    deliver_decision: Callable[..., None]
    confirm_identity: Callable[..., str]

    def _arguments(
        self,
        *,
        checker_id: int,
        session_generation: int,
        request_event_id: int,
        expected_request: str,
    ) -> CanonicalReviewIdentity:
        if (
            type(checker_id) is not int
            or checker_id != self.checker_id
            or type(session_generation) is not int
            or not 0 < session_generation < 2**63
            or type(request_event_id) is not int
            or request_event_id != self.request_event_id
            or type(expected_request) is not str
            or expected_request != self.request_fingerprint
            or re.fullmatch(r'[a-f0-9]{64}', expected_request) is None
        ):
            raise ActionProofDenied('Protected canonical reviewer request is not current.')
        return CanonicalReviewIdentity(
            checker_id=checker_id,
            session_generation=session_generation,
            request_event_id=request_event_id,
            expected_request=expected_request,
        )

    def observe(
        self,
        *,
        checker_id: int,
        session_generation: int,
        request_event_id: int,
        expected_request: str,
    ) -> tuple[InventoryDecisionProofBinding, datetime, InventoryReviewSnapshot]:
        arguments = self._arguments(
            checker_id=checker_id,
            session_generation=session_generation,
            request_event_id=request_event_id,
            expected_request=expected_request,
        )
        binding, expires, snapshot = self.observe_snapshot(**arguments)
        if (
            type(binding) is not InventoryDecisionProofBinding
            or (binding.actor_id, binding.session_generation) != (checker_id, session_generation)
            or type(binding.intent_digest) is not str
            or re.fullmatch(r'[a-f0-9]{64}', binding.intent_digest) is None
            or not isinstance(expires, datetime)
            or expires.utcoffset() != timedelta(0)
            or expires <= datetime.now(UTC)
            or type(snapshot) is not InventoryReviewSnapshot
            or type(snapshot.fingerprint) is not str
            or re.fullmatch(r'[a-f0-9]{64}', snapshot.fingerprint) is None
            or type(snapshot.control_planes) is not int
            or type(snapshot.workers) is not int
            or (snapshot.control_planes, snapshot.workers) != (1, 2)
        ):
            raise ActionProofDenied('Protected canonical reviewer observation is not current.')
        return binding, expires, snapshot

    def confirm(
        self,
        *,
        checker_id: int,
        session_generation: int,
        request_event_id: int,
        expected_request: str,
        password: str,
        totp_code: str,
    ) -> str:
        binding, expires, _ = self.observe(
            checker_id=checker_id,
            session_generation=session_generation,
            request_event_id=request_event_id,
            expected_request=expected_request,
        )
        return self.confirm_identity(
            checker_id=checker_id,
            session_generation=session_generation,
            request_event_id=request_event_id,
            expected_request=expected_request,
            password=password,
            totp_code=totp_code,
            expected_observation=(binding, expires),
        )

    def approve(
        self,
        *,
        checker_id: int,
        session_generation: int,
        request_event_id: int,
        expected_request: str,
        proof_handle: str,
    ) -> None:
        arguments = self._arguments(
            checker_id=checker_id,
            session_generation=session_generation,
            request_event_id=request_event_id,
            expected_request=expected_request,
        )
        if type(proof_handle) is not str or re.fullmatch(r'[A-Za-z0-9_-]{43}', proof_handle) is None:
            raise ActionProofDenied('Protected canonical reviewer proof is unavailable.')
        self.deliver_decision(**arguments, proof_handle=proof_handle)
