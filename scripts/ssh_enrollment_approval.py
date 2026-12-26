"""Prepare and verify SSH installer approval packets without any signing key."""

from __future__ import annotations

import argparse
import base64
import hmac
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.common.secret_provider_contracts import SecretProviderError
from scripts.ssh_native_enrollment import (
    CUSTODY_PURPOSE,
    LOCAL_SCHEMA,
    SCHEMA,
    _unique,
    parse_dual_approval,
    public_key_sha256,
    qualify_admission_statement,
    read_private_file,
)

_LIMIT = 8192


@dataclass(frozen=True, slots=True)
class ApprovalTrust:
    requester: str
    checker: str
    custodian_pin: bytes = field(repr=False)
    reviewer_pin: bytes = field(repr=False)


def _deny() -> SecretProviderError:
    return SecretProviderError('SSH enrollment approval is not qualified.')


def _signer(raw: bytes) -> Ed25519PublicKey:
    key = serialization.load_pem_public_key(raw)
    if not isinstance(key, Ed25519PublicKey):
        raise _deny()
    return key


def _trust_keys(trust: ApprovalTrust) -> tuple[Ed25519PublicKey, Ed25519PublicKey]:
    custodian, reviewer = _signer(trust.custodian_pin), _signer(trust.reviewer_pin)
    if (
        not all(
            isinstance(value, str) and re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,63}', value)
            for value in (trust.requester, trust.checker)
        )
        or trust.requester == trust.checker
        or hmac.compare_digest(public_key_sha256(custodian), public_key_sha256(reviewer))
    ):
        raise _deny()
    return custodian, reviewer


def _statement(
    payload: bytes,
    *,
    trust: ApprovalTrust,
    target: str,
    source: str,
    image: str,
    cluster: str,
    now: datetime,
    local: bool = False,
) -> tuple[Ed25519PublicKey, Ed25519PublicKey]:
    if not isinstance(payload, bytes) or not 0 < len(payload) <= _LIMIT or not payload.isascii():
        raise _deny()
    owner, reviewer = _trust_keys(trust)
    statement = json.loads(payload, object_pairs_hook=_unique)
    admission = qualify_admission_statement(
        payload, target=target, source=source, image=image, cluster=cluster, now=now, local=local
    )
    if (
        payload != canonical_statement(statement)
        or statement['requester'] != trust.requester
        or statement['checker'] != trust.checker
        or any(hmac.compare_digest(admission.fingerprint, public_key_sha256(key)) for key in (owner, reviewer))
    ):
        raise _deny()
    return owner, reviewer


def make_enrollment_payload(
    *,
    target: str,
    source: str,
    image: str,
    cluster: str,
    record: str,
    mode: str,
    username: str,
    public_credential: bytes,
    trust: ApprovalTrust,
    now: datetime,
    local: bool = False,
    review_expires_at: datetime | None = None,
) -> bytes:
    try:
        deadline = now + timedelta(minutes=5)
        if review_expires_at is not None:
            if not local or review_expires_at.utcoffset() != timedelta(0) or review_expires_at <= now:
                raise _deny()
            deadline = min(deadline, review_expires_at)
        if not isinstance(public_credential, bytes) or not 0 < len(public_credential) <= 4096:
            raise _deny()
        raw = public_credential.strip()
        if raw.startswith(b'ssh-ed25519 '):
            if b'\n' in raw or b'\r' in raw:
                raise _deny()
            public = serialization.load_ssh_public_key(raw)
        else:
            public = serialization.load_pem_public_key(raw)
        if not isinstance(public, Ed25519PublicKey):
            raise _deny()
        payload = canonical_statement(
            {
                'schema': LOCAL_SCHEMA if local else SCHEMA,
                'target': target,
                'source': source,
                'image': image,
                'cluster': cluster,
                'record': record,
                'mode': mode,
                'username': username,
                'public_key_sha256': public_key_sha256(public),
                'requester': trust.requester,
                'checker': trust.checker,
                'issued_at': now.isoformat(),
                'expires_at': deadline.isoformat(),
            }
        )
        _statement(
            payload, trust=trust, target=target, source=source, image=image, cluster=cluster, now=now, local=local
        )
        return payload
    except Exception:
        raise _deny() from None


def custodian_statement(
    payload: bytes,
    *,
    trust: ApprovalTrust,
    target: str,
    source: str,
    image: str,
    cluster: str,
    now: datetime,
    local: bool = False,
) -> bytes:
    try:
        _statement(
            payload, trust=trust, target=target, source=source, image=image, cluster=cluster, now=now, local=local
        )
        return CUSTODY_PURPOSE + payload
    except Exception:
        raise _deny() from None


def review_statement(
    payload: bytes,
    *,
    owner_signature: bytes,
    trust: ApprovalTrust,
    target: str,
    source: str,
    image: str,
    cluster: str,
    now: datetime,
    local: bool = False,
) -> bytes:
    try:
        owner, _ = _statement(
            payload, trust=trust, target=target, source=source, image=image, cluster=cluster, now=now, local=local
        )
        if len(owner_signature) != 64:
            raise _deny()
        owner.verify(owner_signature, CUSTODY_PURPOSE + payload)
        return payload
    except Exception:
        raise _deny() from None


def package_approval(
    payload: bytes,
    *,
    owner_signature: bytes,
    reviewer_signature: bytes,
    trust: ApprovalTrust,
    target: str,
    source: str,
    image: str,
    cluster: str,
    now: datetime,
    local: bool = False,
) -> bytes:
    try:
        reviewed = review_statement(
            payload,
            owner_signature=owner_signature,
            trust=trust,
            target=target,
            source=source,
            image=image,
            cluster=cluster,
            now=now,
            local=local,
        )
        if len(reviewer_signature) != 64:
            raise _deny()
        packet = canonical_statement(
            {
                'admission': base64.b64encode(reviewed).decode('ascii'),
                'signature': base64.b64encode(reviewer_signature).decode('ascii'),
                'custodian_signature': base64.b64encode(owner_signature).decode('ascii'),
            }
        )
        parse_dual_approval(
            packet,
            trust.custodian_pin,
            trust.reviewer_pin,
            target=target,
            source=source,
            image=image,
            cluster=cluster,
            now=now,
            local=local,
        )
        return packet
    except Exception:
        raise _deny() from None


def _operator_trust(path: Path) -> tuple[ApprovalTrust, dict[str, str]]:
    authority = json.loads(read_private_file(path, _LIMIT), object_pairs_hook=_unique)
    if (
        not isinstance(authority, dict)
        or set(authority)
        != {'target', 'source', 'image', 'cluster', 'requester', 'checker', 'custodian_pin', 'reviewer_pin'}
        or not all(isinstance(value, str) for value in authority.values())
    ):
        raise _deny()
    trust = ApprovalTrust(
        authority['requester'],
        authority['checker'],
        authority['custodian_pin'].encode('ascii'),
        authority['reviewer_pin'].encode('ascii'),
    )
    return trust, {name: authority[name] for name in ('target', 'source', 'image', 'cluster')}


def _signature(path: Path) -> bytes:
    raw = read_private_file(path, 130).strip()
    if re.fullmatch(rb'[a-f0-9]{128}', raw) is None:
        raise _deny()
    return bytes.fromhex(raw.decode('ascii'))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--authority', type=Path, required=True, help='Deployment-owned exact target and public pins.')
    parser.add_argument(
        '--local-devcontainer', action='store_true', help='Prepare local review evidence only; does not enroll SSH.'
    )
    actions = parser.add_subparsers(dest='action', required=True)
    prepare = actions.add_parser('prepare')
    prepare.add_argument('--record', required=True)
    prepare.add_argument('--mode', choices=('create', 'verify'), required=True)
    prepare.add_argument('--username', required=True)
    prepare.add_argument('--credential-public', type=Path, required=True)
    for command in ('custodian-statement', 'review-statement', 'package'):
        action = actions.add_parser(command)
        action.add_argument('--payload', type=Path, required=True)
        if command != 'custodian-statement':
            action.add_argument('--custodian-signature', type=Path, required=True)
        if command == 'package':
            action.add_argument('--reviewer-signature', type=Path, required=True)
    args = parser.parse_args()
    try:
        trust, scope = _operator_trust(args.authority)
        now = datetime.now(UTC)
        if args.action == 'prepare':
            output = make_enrollment_payload(
                **scope,
                local=args.local_devcontainer,
                record=args.record,
                mode=args.mode,
                username=args.username,
                public_credential=read_private_file(args.credential_public, 4096),
                trust=trust,
                now=now,
            )
        else:
            payload = read_private_file(args.payload, _LIMIT)
            if args.action == 'custodian-statement':
                output = custodian_statement(payload, **scope, local=args.local_devcontainer, trust=trust, now=now)
            elif args.action == 'review-statement':
                output = review_statement(
                    payload,
                    **scope,
                    local=args.local_devcontainer,
                    owner_signature=_signature(args.custodian_signature),
                    trust=trust,
                    now=now,
                )
            else:
                output = package_approval(
                    payload,
                    **scope,
                    local=args.local_devcontainer,
                    owner_signature=_signature(args.custodian_signature),
                    reviewer_signature=_signature(args.reviewer_signature),
                    trust=trust,
                    now=now,
                )
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        print('SSH approval not qualified; no output written.', file=sys.stderr)
        return 1
    sys.stdout.buffer.write(output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
