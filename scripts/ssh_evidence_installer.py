"""Network-disconnected root-side public proof qualifier and immutable installer.

The portable operator supplies only canonical public evidence and a live
validator response from the authenticated current workspace. No database
connection material, provider credential, Docker socket or signing key enters
this process.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import EnrolledSSHVersion
from app.secrets_pki.credential_evidence_publication import (
    assemble_credential_evidence,
    prepare_credential_evidence_payload,
)
from scripts.devcontainer.issuer_receipt import install_credential_evidence_with_validator
from scripts.ssh_evidence_delegation import validate_intake

DESTINATION = Path('/issuer-install')


def _deny() -> ValueError:
    return ValueError('Exact SSH evidence installer refused.')


def _encoded(value: str, limit: int) -> bytes:
    raw = base64.b64decode(value, validate=True)
    if not 0 < len(raw) <= limit or base64.b64encode(raw).decode('ascii') != value:
        raise _deny()
    return raw


def qualify_public_packet(packet: dict, *, now: datetime):
    receipt = EnrolledSSHVersion(packet['cluster'], packet['record'], datetime.fromisoformat(packet['created']))
    selection = validate_intake(_encoded(packet['bundle'], 16384), receipt=receipt, cluster=receipt.cluster_id, now=now)
    payload = _encoded(packet['payload'], 16384)
    value = json.loads(payload)
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(selection.verification_key_hex))
    raw = prepare_credential_evidence_payload(
        selection.native.selector,
        deployment=selection.native.deployment,
        issuer_evidence_ref=selection.issuer_evidence_ref,
        verification_key=key,
        issuer_signature=bytes.fromhex(value['issuer_signature']),
        issued_at=selection.issued_at,
        expires_at=selection.expires_at,
        now=now,
    )
    if raw != payload or canonical_statement(value) != payload:
        raise _deny()
    return selection, payload, key


def _line() -> dict:
    raw = sys.stdin.buffer.readline(65537)
    if not raw.endswith(b'\n') or not 0 < len(raw) <= 65536:
        raise _deny()
    result = json.loads(raw)
    if type(result) is not dict or canonical_statement(result) + b'\n' != raw:
        raise _deny()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('qualify', 'qualify-attested', 'install'))
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise _deny()
        packet = _line()
        expected = {'bundle', 'cluster', 'record', 'created', 'payload'}
        if args.mode in ('qualify-attested', 'install'):
            expected.add('signature')
        if set(packet) != expected:
            raise _deny()
        selection, payload, key = qualify_public_packet(packet, now=datetime.now(UTC))
        if args.mode == 'qualify':
            print('QUALIFIED=' + sha256(payload).hexdigest(), flush=True)
            return
        if re.fullmatch(r'[a-f0-9]{128}', packet['signature']) is None:
            raise _deny()
        if args.mode == 'qualify-attested':
            value = json.loads(payload)
            artifact = assemble_credential_evidence(
                selection.native.selector,
                deployment=selection.native.deployment,
                issuer_evidence_ref=selection.issuer_evidence_ref,
                verification_key=key,
                issuer_signature=bytes.fromhex(value['issuer_signature']),
                independent_signature=bytes.fromhex(packet['signature']),
                issued_at=selection.issued_at,
                expires_at=selection.expires_at,
                now=datetime.now(UTC),
            )
            if artifact is None or canonical_statement(json.loads(artifact[1])['payload']) != payload:
                raise _deny()
            print('ATTESTED=' + sha256(payload).hexdigest(), flush=True)
            return

        def live_validator() -> tuple[str, bytes] | None:
            nonce = secrets.token_hex(16)
            print('VALIDATE=' + nonce, flush=True)
            value = _line()
            if set(value) != {'nonce', 'name', 'artifact'} or value['nonce'] != nonce:
                return None
            return value['name'], _encoded(value['artifact'], 16384)

        digest = install_credential_evidence_with_validator(
            DESTINATION,
            selector=selection.native.selector,
            deployment=selection.native.deployment,
            verification_key=key,
            issuer_evidence_ref=selection.issuer_evidence_ref,
            payload=payload,
            independent_signature=bytes.fromhex(packet['signature']),
            issued_at=selection.issued_at,
            expires_at=selection.expires_at,
            clock=lambda: datetime.now(UTC),
            live_validator=live_validator,
        )
        print('INSTALLED=' + digest, flush=True)
    except Exception:
        raise SystemExit('Exact SSH evidence installer refused; preserve target.') from None


if __name__ == '__main__':
    main()
