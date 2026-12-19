"""Inventory publisher boundary: audit review does not grant OpenBao authority."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_publication_review import (
    approve_inventory_publication_request,
    make_inventory_publication_request,
)

NOW = datetime(2026, 12, 19, 5, tzinfo=UTC)
REF = InventoryStoreReference(12, 'openbao', 'c4aaae88-0a9c-49d8-95a3-a38b48f46763', 'kaori-automation', 3, 'a' * 64)
REQUEST = make_inventory_publication_request(REF, requester_id=2, now=NOW)
REVIEW = approve_inventory_publication_request(
    REQUEST, current_reference=REF, reviewer_id=1, reviewer_is_super_admin=True, now=NOW + timedelta(seconds=1)
)


def _publisher():
    from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublisherEnrollment

    return InventoryPublisherEnrollment(
        reference=REF,
        policy_name='kaori-inventory-publish-3-' + REF.fingerprint,
        expires_at=NOW + timedelta(minutes=5),
    )


def _qualify(publisher, **kwargs):
    from app.infrastructure_automation.kubernetes.inventory_publication_review import require_inventory_publish_handoff

    values = {
        'request': REQUEST,
        'review': REVIEW,
        'current_reference': REF,
        'requester_id': 2,
        'now': NOW + timedelta(seconds=30),
    }
    return require_inventory_publish_handoff(enrollment=publisher, **(values | kwargs))


def test_current_exact_review_and_independent_enrollment_bind_the_handoff():
    result = _qualify(_publisher())
    assert result.reference == REF
    assert result.request_fingerprint == REQUEST.fingerprint
    assert result.expires_at == NOW + timedelta(minutes=5)
    assert result.execution_authorized is False


@pytest.mark.parametrize(
    'change',
    [
        {'requester_id': 1},
        {'current_reference': replace(REF, fingerprint='b' * 64)},
        {'current_reference': replace(REF, provider_id=13)},
        {'current_reference': replace(REF, mount='other')},
        {'now': NOW + timedelta(minutes=15)},
        {'review': replace(REVIEW, reviewer_id=2)},
        {'review': replace(REVIEW, publication_authorized=True)},
        {'review': replace(REVIEW, execution_authorized=True)},
    ],
)
def test_changed_inventory_review_or_actor_never_qualifies(change):
    from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublicationReviewDenied

    with pytest.raises(InventoryPublicationReviewDenied):
        _qualify(_publisher(), **change)


@pytest.mark.parametrize('kind', ['unconfigured', 'wrong_policy', 'wrong_reference', 'expired'])
def test_snapshot_approval_never_substitutes_for_exact_publisher_enrollment(kind):
    from app.infrastructure_automation.kubernetes.inventory_publication_review import InventoryPublicationReviewDenied

    publisher = _publisher()
    values = {
        'unconfigured': None,
        'wrong_policy': replace(publisher, policy_name='root'),
        'wrong_reference': replace(publisher, reference=replace(REF, connection_id=4)),
        'expired': replace(publisher, expires_at=NOW + timedelta(seconds=29)),
    }
    with pytest.raises(InventoryPublicationReviewDenied):
        _qualify(values[kind])
