"""Read the current SSH import review using the matching public key only."""

from __future__ import annotations

import argparse
import base64
import hmac
import json
import os
import sys
from contextlib import redirect_stdout
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.exc import SQLAlchemyError

from app.common.secret_provider_contracts import SecretProviderError
from app.infrastructure_automation.ssh_import_review import approved_broker_handoff, public_fingerprint
from scripts.ssh_enrollment_approval import ApprovalTrust, _operator_trust, make_enrollment_payload
from scripts.ssh_native_enrollment import parse_dual_approval, read_private_file


@dataclass(frozen=True, slots=True)
class BrokerReview:
    connection: int
    request_event: int
    approval_event: int
    requester: str
    checker: str
    fingerprint: str
    cluster: str
    expires: datetime


def prepare_reviewed_packet(
    review: BrokerReview, trust: ApprovalTrust, target: dict[str, str], public: bytes, username: str, now: datetime
) -> bytes:
    """Create unsigned bytes, scoped to one audit approval and deployment."""
    if (target['cluster'], trust.requester, trust.checker) != (review.cluster, review.requester, review.checker):
        raise SecretProviderError('UI approval belongs to a different cluster or actor.')
    if not hmac.compare_digest(review.fingerprint, public_fingerprint(public.decode('ascii').strip())):
        raise SecretProviderError('UI approval belongs to a different SSH key.')
    identity = json.dumps(
        ['kaori-local-ssh-import-v1', target['target'], target['source'], target['image'], review.cluster,
         review.connection, review.request_event, review.approval_event],
        separators=(',', ':'),
    )
    return make_enrollment_payload(
        **target, record=str(uuid5(NAMESPACE_URL, identity)), mode='create', username=username,
        public_credential=public, trust=trust, now=now, local=True, review_expires_at=review.expires,
    )


def verify_reviewed_packet(
    review: BrokerReview, trust: ApprovalTrust, target: dict[str, str], public: bytes, username: str,
    now: datetime, packet: bytes,
) -> str:
    """Recheck both existing signatures and return only the packet digest."""
    parse_dual_approval(packet, trust.custodian_pin, trust.reviewer_pin, **target, now=now, local=True)
    try:
        payload = base64.b64decode(json.loads(packet)['admission'], validate=True)
        issued = datetime.fromisoformat(json.loads(payload)['issued_at'])
        expected = prepare_reviewed_packet(review, trust, target, public, username, issued)
        if now >= review.expires or not hmac.compare_digest(payload, expected):
            raise ValueError()
    except (ValueError, TypeError, KeyError, OverflowError):
        raise SecretProviderError('Signed packet does not match the current UI approval.') from None
    return sha256(packet).hexdigest()

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--connection', required=True, type=int)
    parser.add_argument('--authority', type=Path, help='Existing deployment authority with both public pins.')
    parser.add_argument('--packet', type=Path, help='Verify a public dual-signed packet without importing it.')
    parser.add_argument('--username', help='SSH login username, bound by both detached signatures.')
    args = parser.parse_args()
    if bool(args.authority) != bool(args.username) or (args.packet is not None and args.authority is None):
        parser.error('--authority and --username are required together and for --packet')

    if os.environ.get('APP_ENV') != 'development' or os.getuid() != 1000:
        raise SystemExit('Local development workspace required.')
    try:
        raw = sys.stdin.buffer.read(513)
        if not (0 < len(raw) <= 512 and raw.isascii()):
            raise ValueError()
        fingerprint = public_fingerprint(raw.decode('ascii').strip())
        with redirect_stdout(sys.stderr):
            from run import app

            with app.app_context():
                result = approved_broker_handoff(args.connection, fingerprint=fingerprint, now=datetime.now(UTC))
        if args.authority is not None:
            trust, target = _operator_trust(args.authority)
            review = BrokerReview(
                result['connection'], result['request_event'], result['approval_event'], result['requester'],
                result['checker'], result['fingerprint'], result['cluster'], datetime.fromisoformat(result['expires']),
            )
            if args.packet is not None:
                packet = read_private_file(args.packet, 16384)
                digest = verify_reviewed_packet(review, trust, target, raw, args.username, datetime.now(UTC), packet)
                print(json.dumps({'approval_event': review.approval_event, 'packet_sha256': digest,
                                  'provider_write': False}, sort_keys=True))
            else:
                sys.stdout.buffer.write(
                    prepare_reviewed_packet(review, trust, target, raw, args.username, datetime.now(UTC))
                )
            return
    except (OSError, ValueError, SQLAlchemyError, SecretProviderError):
        raise SystemExit('SSH import handoff unavailable: no current approval matching this public key.') from None
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))


if __name__ == '__main__':
    main()
