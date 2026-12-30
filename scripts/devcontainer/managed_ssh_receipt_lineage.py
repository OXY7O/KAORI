"""Renewal-stable native role identity, separate from current proof authority.

Only independently authenticated expired receipts with identical authority
fields may establish a historical role-name anchor. The live deployment
receipt remains the only authority for credential proof and lifetime checks.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.secrets_pki import issuer_authority
from app.security.authority_files import read_expired_deployment_receipts


@dataclass(frozen=True, slots=True, repr=False)
class ManagedReceiptLineage:
    current_ref: str
    anchor_ref: str
    history: tuple[str, ...]


def _deny():
    return ValueError('Managed SSH receipt renewal lineage is unavailable or unqualified.')


def qualify_receipt_lineage(deployment, current: bytes, archived: tuple[tuple[str, bytes], ...], pin: bytes, *, now):
    """Validate signed bytes purely; no authority or role is issued here."""
    try:
        if (
            type(deployment) is not issuer_authority.DeploymentAuthority
            or type(archived) is not tuple
            or len(archived) > 128
        ):
            raise _deny()
        schema = 'kaori.secrets.issuer_deployment.v1'
        live = issuer_authority.inspect_signed_authority(current, pin, schema=schema, now=now)
        if live is None or live[1:] != (deployment.issued_at, deployment.expires_at, deployment.evidence_ref):
            raise _deny()
        identity = {
            'schema': schema,
            'state': 'active',
            'scope': asdict(deployment.scope),
            'transit': asdict(deployment.transit),
            'key_sha256': deployment.transit.key_sha256,
            'source_owner_id': deployment.source_owner_id,
            'checker_id': deployment.checker_id,
        }

        def exact(payload):
            return canonical_statement(
                {k: v for k, v in payload.items() if k not in ('issued_at', 'expires_at')}
            ) == canonical_statement(identity)

        if not exact(live[0]):
            raise _deny()
        history = []
        for ref, raw in archived:
            if (
                type(raw) is not bytes
                or not 0 < len(raw) <= 16384
                or sha256(raw).hexdigest() != ref
                or raw.strip() != raw
            ):
                raise _deny()
            issued = datetime.fromisoformat(json.loads(raw)['payload']['issued_at'])
            parsed = issuer_authority.inspect_signed_authority(raw, pin, schema=schema, now=issued)
            if parsed is None or parsed[3] != ref or not exact(parsed[0]):
                raise _deny()
            history.append((parsed[1], parsed[2], ref))
        history.sort()
        if len({item[2] for item in history}) != len(history):
            raise _deny()
        for (_, expires, _), (issued, _, _) in zip(history, [*history[1:], (live[1], live[2], live[3])]):
            if expires > issued:
                raise _deny()
        refs = tuple(item[2] for item in history)
        return ManagedReceiptLineage(live[3], live[3], refs)
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
        raise _deny() from None


def bind_managed_receipt_lineage(selection, *, now):
    """Every managed ingress independently re-reads the protected public lineage."""
    deployment = selection.native.deployment
    name = f'deployment-{deployment.scope.deployment_ref}.json'
    pin = issuer_authority._read_authority_file('root.pub')
    current = issuer_authority._read_authority_file(name)
    archive = read_expired_deployment_receipts(issuer_authority._AUTHORITY_DIR, deployment.scope.deployment_ref)
    if pin is None or current is None or archive is None:
        raise _deny()
    qualified = qualify_receipt_lineage(deployment, current, archive, pin, now=now)
    if (
        issuer_authority._read_authority_file('root.pub') != pin
        or issuer_authority._read_authority_file(name) != current
        or read_expired_deployment_receipts(issuer_authority._AUTHORITY_DIR, deployment.scope.deployment_ref) != archive
    ):
        raise _deny()
    return replace(selection, managed_receipt_lineage=qualified)


def same_receipt_lineage(left, right):
    """Current protected history must agree even when one side selected an installed plan."""
    first, second = left.managed_receipt_lineage, right.managed_receipt_lineage
    if first is None or second is None:
        return first is second
    return (first.current_ref, first.history) == (second.current_ref, second.history)
