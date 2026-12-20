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
    dispatch_inventory_approval,
    load_inventory_publication_approval,
)
from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import plan_inventory_publisher_enrollment
from app.infrastructure_automation.kubernetes.inventory_store import (
    LocalInventoryStoreIntent,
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
