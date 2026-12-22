"""Verify an independent deployment decision before constructing local publisher intake."""

from __future__ import annotations

import hmac
import re
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from scripts.inventory_native_enrollment import parse_admission

_CANDIDATE_KEYS = {
    'schema',
    'target',
    'source_sha',
    'image',
    'cluster_id',
    'inventory_review_event',
    'review_expires_at',
    'enrollment_authorized',
    'publication_authorized',
    'execution_authorized',
    'plan',
}
_DECISION_KEYS = {'schema', 'candidate_sha256', 'action', 'issued_at', 'expires_at', 'signature'}
_SHA = re.compile(r'[a-f0-9]{64}')
_SIG = re.compile(r'[a-f0-9]{128}')


def _utc(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError()
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise ValueError()
    return parsed


def verify_local_enrollment_decision(
    current_candidate: dict,
    decision: dict,
    *,
    verification_key: Ed25519PublicKey,
    target: str,
    source: str,
    image: str,
    cluster: str,
    now: datetime,
    setup_only: bool = False,
) -> dict:
    """Build intake bytes only from a fresh candidate and an independently pinned signer.

    The caller must derive current_candidate again using live installer metadata and DB review.
    This helper never reads keys, persists files, grants Publish, or calls OpenBao.
    """
    try:
        if (
            not isinstance(current_candidate, dict)
            or set(current_candidate) != _CANDIDATE_KEYS
            or type(setup_only) is not bool
            or current_candidate['schema'] != ('kaori.inventory.publisher.local_setup_candidate.v1' if setup_only
                                               else 'kaori.inventory.publisher.local_candidate.v1')
            or (
                current_candidate['target'],
                current_candidate['source_sha'],
                current_candidate['image'],
                current_candidate['cluster_id'],
            )
            != (target, source, image, cluster)
            or type(current_candidate['inventory_review_event']) is not int
            or current_candidate['inventory_review_event'] <= 0
            or any(current_candidate[key] is not False for key in _CANDIDATE_KEYS if key.endswith('_authorized'))
            or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', target) is None
            or not isinstance(decision, dict)
            or set(decision) != _DECISION_KEYS
            or decision['schema'] != 'kaori.inventory.publisher.local_decision.v1'
            or decision['action'] != ('enroll_inventory_publisher_setup' if setup_only else 'enroll_inventory_publisher')
            or _SIG.fullmatch(decision['signature']) is None
            or _SHA.fullmatch(decision['candidate_sha256']) is None
            or now.utcoffset() != timedelta(0)
        ):
            raise ValueError()
        issued, expiry = _utc(decision['issued_at']), _utc(decision['expires_at'])
        if not (
            issued <= now < expiry <= _utc(current_candidate['review_expires_at'])
            and expiry - issued <= timedelta(minutes=15)
        ):
            raise ValueError()
        raw = canonical_statement(current_candidate)
        if len(raw) > 32768 or not hmac.compare_digest(sha256(raw).hexdigest(), decision['candidate_sha256']):
            raise ValueError()
        statement = canonical_statement({key: value for key, value in decision.items() if key != 'signature'})
        if not verify_statement(
            statement,
            issued_at=issued,
            expires_at=expiry,
            signature=bytes.fromhex(decision['signature']),
            verification_key=verification_key,
            now=now,
        ):
            raise ValueError()
        admission = {
            'schema': 'kaori.inventory.publisher.local_admission.v1',
            'target': target,
            'source_sha': source,
            'image': image,
            'cluster_id': cluster,
            'expires_at': expiry.isoformat(),
            'plan': current_candidate['plan'],
        }
        encoded = canonical_statement(admission)
        parse_admission(
            encoded.decode('ascii'), target=target, source=source, image=image, cluster=cluster, now=now, local=True
        )
        return admission
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise ValueError('No current signed local publisher enrollment decision.') from None
