"""Purpose-specific installation of an explicitly signed initial Access intent.

Only public bytes reach this isolated installer. Distinct immutable nonce files
preserve all prior evidence, including expired or consumed authorizations.
"""

from __future__ import annotations

import argparse
import fcntl
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.secrets_pki.issuer_access_bootstrap import _PURPOSE, initial_role_intent_filename
from app.secrets_pki.issuer_authority import inspect_signed_authority
from scripts.devcontainer.issuer_receipt import _bounded, _read_public_install_file, _write_once_public_receipt


def install_access_intent(signed: bytes, approved: bytes, directory: Path, *, now: datetime) -> str:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError('Unsafe authority directory.')
        fcntl.flock(fd, fcntl.LOCK_EX)
        pin = _read_public_install_file(fd, 'root.pub', 66)
        verified = inspect_signed_authority(signed, pin, schema=_PURPOSE, now=now)
        if verified is None or signed != signed.strip() or canonical_statement(verified[0]) != approved:
            raise ValueError('Invalid exact signed Access intent.')
        payload, issued, expires, digest = verified
        if expires - issued > timedelta(minutes=10) or set(payload) != {
            'schema',
            'state',
            'plan_sha256',
            'deployment_ref',
            'deployment_evidence_ref',
            'nonce',
            'issued_at',
            'expires_at',
        }:
            raise ValueError('Invalid Access intent scope.')
        name = initial_role_intent_filename(payload['plan_sha256'], payload['nonce'])
        # Existing deployment evidence is verified independently under same pin.
        import re

        ref = payload['deployment_ref']
        if not isinstance(ref, str) or re.fullmatch(r'[a-f0-9]{64}', ref) is None:
            raise ValueError('Invalid deployment reference.')
        deployment = _read_public_install_file(fd, f'deployment-{ref}.json', 16384)
        current = inspect_signed_authority(deployment, pin, schema='kaori.secrets.issuer_deployment.v1', now=now)
        if current is None or current[3] != payload['deployment_evidence_ref'] or expires > current[2]:
            raise ValueError('Deployment evidence changed.')

        def verify_context() -> None:
            if (
                _read_public_install_file(fd, 'root.pub', 66) != pin
                or _read_public_install_file(fd, f'deployment-{ref}.json', 16384) != deployment
            ):
                raise ValueError('Deployment custody changed.')

        actual = _write_once_public_receipt(fd, name, signed, verify_context)
        verify_context()
        if actual != signed:
            raise ValueError('Immutable intent identity already exists.')
        return digest
    finally:
        os.close(fd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('approved', type=Path)
    parser.add_argument('signed', type=Path)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Isolated installer must own authority files.')
    try:
        result = install_access_intent(
            _bounded(args.signed, 16384),
            _bounded(args.approved, 16384),
            Path('/run/kaori/issuer-authority'),
            now=datetime.now(UTC),
        )
    except (OSError, ValueError):
        parser.exit(1, 'Access intent installation denied; preserve existing evidence.\n')
    print('INITIAL_ISSUER_ACCESS_INTENT_INSTALLED=' + result)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
