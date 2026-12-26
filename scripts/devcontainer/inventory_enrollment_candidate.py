"""Prepare a public-only local inventory publisher candidate for separate approval."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.extensions import db
from app.infrastructure_automation.kubernetes.inventory_publication_audit import (
    _actor_scope,
    _latest,
    _read_actor,
    _utc,
    dispatch_inventory_approval,
    load_inventory_publication_approval,
)
from app.infrastructure_automation.kubernetes.inventory_publication_review import make_inventory_publication_request
from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import plan_inventory_publisher_enrollment
from app.infrastructure_automation.kubernetes.inventory_store import (
    LocalInventoryStoreIntent,
    reference_for_inventory_observation,
    reference_for_inventory_review,
)


def prepare_candidate(
    *,
    target: str,
    source: str,
    image: str,
    connection: int,
    provider: int,
    cluster: str,
    requester: int,
    review_event: int,
    public_pem: str,
    now: datetime,
) -> dict:
    """Bind a non-authorizing proposal to the exact reviewed local snapshot."""
    if (
        re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', target) is None
        or re.fullmatch(r'[a-f0-9]{40}', source) is None
        or re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None
        or any(
            type(item) is not int or not 1 <= item <= 2_147_483_647
            for item in (connection, provider, requester, review_event)
        )
        or str(UUID(cluster)) != cluster
        or now.utcoffset() != timedelta(0)
    ):
        raise ValueError('Exact local project, runtime image, source and review are required.')
    try:
        fingerprint, pod, service, expiry = dispatch_inventory_approval(
            connection, requester_id=requester, expected_review_id=review_event, now=now
        )
        reference = reference_for_inventory_review(
            LocalInventoryStoreIntent(connection, provider, cluster, 'kaori-automation', pod, service)
        )
        if reference.fingerprint != fingerprint:
            raise ValueError('Approved inventory no longer matches the current snapshot.')
        load_inventory_publication_approval(reference, requester_id=requester, expected_review_id=review_event, now=now)
        return {
            'schema': 'kaori.inventory.publisher.local_candidate.v1',
            'target': target,
            'source_sha': source,
            'image': image,
            'cluster_id': cluster,
            'inventory_review_event': review_event,
            'review_expires_at': expiry.isoformat(),
            'enrollment_authorized': False,
            'publication_authorized': False,
            'execution_authorized': False,
            'plan': plan_inventory_publisher_enrollment(reference, public_pem),
        }
    finally:
        db.session.rollback()



def prepare_pending_setup_candidate(
    *, target: str, source: str, image: str, connection: int, provider: int,
    cluster: str, requester: int, review_event: int, public_pem: str, now: datetime,
) -> dict:
    """Prepare initial deployment registration, never a checker decision.

    Rebuild the pending snapshot from canonical metadata in an independent
    read-only installer context. The signed setup action is distinct from the
    existing reviewed-only enrollment path and cannot authorize publication.
    """
    if (
        re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', target) is None
        or re.fullmatch(r'[a-f0-9]{40}', source) is None
        or re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None
        or any(type(item) is not int or not 1 <= item <= 2_147_483_647
               for item in (connection, provider, requester, review_event))
        or str(UUID(cluster)) != cluster or now.utcoffset() != timedelta(0)
    ):
        raise ValueError('Exact pending installer scope required.')
    try:
        event = _latest(connection, lock=False)
        record = event.metadata_json if event is not None else None
        if (
            type(record) is not dict or event.id != review_event
            or event.action != 'automation.inventory.publication_requested'
            or event.actor_user_id != requester or record.get('requester_id') != requester
            or record.get('state') != 'pending' or record.get('publication_authorized') is not False
            or record.get('execution_authorized') is not False
            or type(record.get('assigned_reviewer_id')) is not int
            or record['assigned_reviewer_id'] == requester
        ):
            raise ValueError('No current pending setup request.')
        maker, checker = _read_actor(requester), _read_actor(record['assigned_reviewer_id'])
        if (
            maker is None or checker is None or checker.auth_source != 'database' or checker.is_super_admin is not True
            or _actor_scope(maker) != record.get('requester_access')
            or _actor_scope(checker) != record.get('reviewer_access')
        ):
            raise ValueError('Pending setup actors changed.')
        requested, expiry = _utc(record.get('requested_at')), _utc(record.get('expires_at'))
        if not requested <= now < expiry:
            raise ValueError('Pending setup request expired.')
        reference = reference_for_inventory_observation(LocalInventoryStoreIntent(
            connection, provider, cluster, 'kaori-automation', record['pod_cidr'], record['service_cidr'],
        ))
        rebuilt = make_inventory_publication_request(reference, requester_id=requester, now=requested)
        if (
            reference.fingerprint != record.get('inventory_fingerprint')
            or rebuilt.fingerprint != record.get('request_fingerprint') or rebuilt.expires_at != expiry
        ):
            raise ValueError('Pending setup snapshot changed.')
        return {
            'schema': 'kaori.inventory.publisher.local_setup_candidate.v1',
            'target': target, 'source_sha': source, 'image': image, 'cluster_id': cluster,
            'inventory_review_event': review_event, 'review_expires_at': expiry.isoformat(),
            'enrollment_authorized': False, 'publication_authorized': False, 'execution_authorized': False,
            'plan': plan_inventory_publisher_enrollment(reference, public_pem),
        }
    finally:
        db.session.rollback()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('target', 'source', 'image', 'cluster'):
        parser.add_argument('--' + name, required=True)
    for name in ('connection', 'provider', 'requester', 'review_event'):
        parser.add_argument('--' + name.replace('_', '-'), required=True, type=int)
    args = parser.parse_args()
    if os.environ.get('APP_ENV') != 'development' or os.geteuid() != 1000:
        raise SystemExit('The candidate tool requires the local development workspace.')
    try:
        public = sys.stdin.buffer.read(1025)
        if not 0 < len(public) <= 1024 or not public.startswith(b'-----BEGIN PUBLIC KEY-----\n'):
            raise ValueError('Invalid publisher public key.')
        with redirect_stdout(sys.stderr):
            from run import app

            with app.app_context():
                candidate = prepare_candidate(**vars(args), public_pem=public.decode('ascii'), now=datetime.now(UTC))
    except (ValueError, OSError):
        raise SystemExit(
            'Publisher candidate could not be prepared from the supplied public key and current review.'
        ) from None
    print(json.dumps(candidate, sort_keys=True, separators=(',', ':')))


if __name__ == '__main__':
    main()
