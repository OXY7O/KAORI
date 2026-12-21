"""Protected caller transaction for proof-bound Inventory Review approval.

Not an HTTP handler, identity verifier, or publisher. Only an independently
authenticated checker boundary may call this service.
"""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

from app.access.authentication.action_proof import (
    InventoryDecisionProofBinding,
    stage_consume_inventory_decision_proof,
)
from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.kubernetes import inventory_publication_audit as audit
from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublicationReviewDenied
from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
from app.infrastructure_automation.security_review import begin_security_review_transaction


def inventory_approval_proof_binding(
    intent: LocalInventoryStoreIntent, *, checker_id: int, session_generation: int,
    request_event_id: int, expected_request: str,
) -> tuple[InventoryDecisionProofBinding, datetime]:
    """Derive scope from the current, locked pending event and canonical snapshot."""
    if type(request_event_id) is not int or not 0 < request_event_id < 2**63:
        raise InventoryPublicationReviewDenied('The reviewed request is no longer current.')
    event = audit._latest(intent.connection_id)
    if event is None or event.id != request_event_id:
        raise InventoryPublicationReviewDenied('The reviewed request is no longer current.')
    pending = audit.pending_inventory_review_inputs(
        intent.connection_id, viewer_id=checker_id, expected_event_id=request_event_id,
    )
    if pending != (intent.pod_cidr, intent.service_cidr, expected_request):
        raise InventoryPublicationReviewDenied('The reviewed request is no longer current.')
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
    return InventoryDecisionProofBinding(checker_id, session_generation, digest), expires


def commit_inventory_approval_with_proof(
    intent: LocalInventoryStoreIntent, *, checker_id: int, session_generation: int,
    request_event_id: int, expected_request: str, proof_handle: str,
) -> dict[str, Any]:
    """Re-resolve the action, then commit proof consumption and decision together."""
    committed = False
    try:
        begin_security_review_transaction()
        binding, _ = inventory_approval_proof_binding(
            intent, checker_id=checker_id, session_generation=session_generation,
            request_event_id=request_event_id, expected_request=expected_request,
        )
        stage_consume_inventory_decision_proof(binding, proof_handle, now=datetime.now(UTC))
        decision = audit._stage_inventory_review_decision(
            intent, actor_id=checker_id, expected_request=expected_request,
            expected_request_event_id=request_event_id,
        )
        db.session.commit()
        committed = True
        return decision
    finally:
        if not committed:
            db.session.rollback()
