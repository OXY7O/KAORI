"""Exact inventory publication review contract; never a provider capability."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hmac import compare_digest

from app.common.kubespray_inventory_contracts import digest
from app.infrastructure_automation.kubernetes.inventory_kv import (
    InventoryStoreReference,
    render_inventory_publication_policy,
)

_REVIEW_WINDOW = timedelta(minutes=15)


class InventoryPublicationReviewDenied(ValueError):
    """Sanitized denial for stale or unqualified inventory review."""


@dataclass(frozen=True, slots=True)
class InventoryPublicationRequest:
    reference: InventoryStoreReference
    requester_id: int
    requested_at: datetime
    expires_at: datetime
    fingerprint: str


@dataclass(frozen=True, slots=True)
class InventoryPublicationReview:
    request_fingerprint: str
    reviewer_id: int
    reviewed_at: datetime
    expires_at: datetime
    publication_authorized: bool = False
    execution_authorized: bool = False


def _deny() -> InventoryPublicationReviewDenied:
    return InventoryPublicationReviewDenied('Inventory publication review is missing, stale or not independent.')


def _utc(now: datetime) -> datetime:
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise _deny()
    return now.astimezone(UTC)


def make_inventory_publication_request(
    reference: InventoryStoreReference, *, requester_id: int, now: datetime
) -> InventoryPublicationRequest:
    """Bind a review proposal to a freshly re-derived inventory reference."""
    if (
        not isinstance(reference, InventoryStoreReference)
        or type(requester_id) is not int
        or requester_id <= 0
        or not isinstance(reference.cluster_id, str)
        or not 1 <= len(reference.cluster_id) <= 80
        or not reference.cluster_id.isascii()
        or not all(char.isalnum() or char in '-_' for char in reference.cluster_id)
    ):
        raise _deny()
    try:
        render_inventory_publication_policy(reference)
    except (TypeError, ValueError):
        raise _deny() from None
    started = _utc(now)
    expiry = started + _REVIEW_WINDOW
    fingerprint = digest(
        {
            'schema': 'kaori.kubespray.inventory_publication_request.v1',
            'reference': asdict(reference),
            'requester_id': requester_id,
            'requested_at': started.isoformat(),
            'expires_at': expiry.isoformat(),
        }
    )
    return InventoryPublicationRequest(reference, requester_id, started, expiry, fingerprint)


def approve_inventory_publication_request(
    request: InventoryPublicationRequest,
    *,
    current_reference: InventoryStoreReference,
    reviewer_id: int,
    reviewer_is_super_admin: bool,
    now: datetime,
) -> InventoryPublicationReview:
    """Record shape only; caller owns current RBAC, transaction, and audit.

    The checker flag must be derived from the authenticated actor, never the
    submitted payload. A matching review does not install a policy, authorize
    OpenBao I/O, or grant a provisioning run.
    """
    moment = _utc(now)
    if (
        not isinstance(request, InventoryPublicationRequest)
        or type(reviewer_id) is not int
        or reviewer_id <= 0
        or reviewer_is_super_admin is not True
        or reviewer_id == request.requester_id
        or request.reference != current_reference
    ):
        raise _deny()
    rebuilt = make_inventory_publication_request(
        current_reference, requester_id=request.requester_id, now=request.requested_at
    )
    if (
        not isinstance(request.fingerprint, str)
        or not request.fingerprint.isascii()
        or not compare_digest(rebuilt.fingerprint, request.fingerprint)
        or request.expires_at != rebuilt.expires_at
        or not rebuilt.requested_at <= moment < rebuilt.expires_at
    ):
        raise _deny()
    return InventoryPublicationReview(request.fingerprint, reviewer_id, moment, rebuilt.expires_at)


@dataclass(frozen=True, slots=True)
class InventoryPublisherEnrollment:
    """Exact, time-bounded evidence from a trusted deployment-side resolver.

    The web request must never construct this from user data or an approval.
    This value contains no bearer token, signing key, or provider client.
    """

    reference: InventoryStoreReference
    policy_name: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class InventoryPublishHandoff:
    """Bound handoff for a separately authorized publisher, not a write grant."""

    reference: InventoryStoreReference
    request_fingerprint: str
    expires_at: datetime
    execution_authorized: bool = False


def inventory_publisher_policy_name(reference: InventoryStoreReference) -> str:
    """Identify the dedicated create/read ACL for one immutable inventory."""
    render_inventory_publication_policy(reference)
    return f'kaori-inventory-publish-{reference.connection_id}-{reference.fingerprint}'


def require_inventory_publish_handoff(
    *,
    request: InventoryPublicationRequest,
    review: InventoryPublicationReview,
    current_reference: InventoryStoreReference,
    enrollment: InventoryPublisherEnrollment | None,
    requester_id: int,
    now: datetime,
) -> InventoryPublishHandoff:
    """Rebind current review and independent publisher evidence without I/O.

    Callers must independently verify current actors and enrollment before
    constructing these inputs. The deployment-side publisher must recheck
    this handoff and its actual native policy immediately before any write.
    """
    moment = _utc(now)
    if (
        not isinstance(request, InventoryPublicationRequest)
        or not isinstance(review, InventoryPublicationReview)
        or not isinstance(enrollment, InventoryPublisherEnrollment)
        or type(requester_id) is not int
        or requester_id != request.requester_id
        or type(review.reviewer_id) is not int
        or review.reviewer_id < 1
        or review.reviewer_id == requester_id
        or current_reference != request.reference
        or enrollment.reference != current_reference
        or review.request_fingerprint != request.fingerprint
        or review.publication_authorized is not False
        or review.execution_authorized is not False
    ):
        raise _deny()
    try:
        policy_name = inventory_publisher_policy_name(current_reference)
        canonical = make_inventory_publication_request(
            current_reference, requester_id=requester_id, now=request.requested_at
        )
    except (TypeError, ValueError):
        raise _deny() from None
    reviewed_at = _utc(review.reviewed_at)
    expires_at = min(canonical.expires_at, _utc(enrollment.expires_at))
    if (
        canonical != request
        or review.expires_at != canonical.expires_at
        or enrollment.policy_name != policy_name
        or not canonical.requested_at <= reviewed_at <= moment < expires_at
    ):
        raise _deny()
    return InventoryPublishHandoff(current_reference, canonical.fingerprint, expires_at)
