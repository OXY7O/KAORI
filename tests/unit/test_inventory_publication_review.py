"""Independent, non-authorizing review for an exact inventory snapshot."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_publication_review import (
    InventoryPublicationReviewDenied,
    approve_inventory_publication_request,
    make_inventory_publication_request,
)

NOW = datetime(2026, 12, 18, 15, tzinfo=UTC)
REF = InventoryStoreReference(1, 'openbao', 'cluster-x300', 'kaori-automation', 3, 'a' * 64)


def test_independent_review_matches_snapshot_and_never_grants_authority():
    request = make_inventory_publication_request(REF, requester_id=2, now=NOW)
    review = approve_inventory_publication_request(
        request, current_reference=REF, reviewer_id=1, reviewer_is_super_admin=True, now=NOW + timedelta(minutes=1)
    )
    assert review.request_fingerprint == request.fingerprint
    assert review.reviewer_id == 1
    assert review.publication_authorized is False
    assert review.execution_authorized is False


@pytest.mark.parametrize(
    ('reference', 'reviewer_id', 'is_super_admin', 'now'),
    [
        (replace(REF, fingerprint='b' * 64), 1, True, NOW),
        (replace(REF, connection_id=4), 1, True, NOW),
        (replace(REF, cluster_id='other-cluster'), 1, True, NOW),
        (REF, 2, True, NOW),
        (REF, 1, False, NOW),
        (REF, 1, True, NOW + timedelta(minutes=15)),
        (REF, 1, True, NOW - timedelta(seconds=1)),
    ],
)
def test_review_denies_changed_or_unqualified_request(reference, reviewer_id, is_super_admin, now):
    request = make_inventory_publication_request(REF, requester_id=2, now=NOW)
    with pytest.raises(InventoryPublicationReviewDenied):
        approve_inventory_publication_request(
            request,
            current_reference=reference,
            reviewer_id=reviewer_id,
            reviewer_is_super_admin=is_super_admin,
            now=now,
        )


def test_review_rejects_mutated_request_body_even_with_same_snapshot():
    request = make_inventory_publication_request(REF, requester_id=2, now=NOW)
    with pytest.raises(InventoryPublicationReviewDenied):
        approve_inventory_publication_request(
            replace(request, requester_id=3),
            current_reference=REF,
            reviewer_id=1,
            reviewer_is_super_admin=True,
            now=NOW,
        )
