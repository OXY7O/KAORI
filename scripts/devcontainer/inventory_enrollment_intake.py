"""Materialize protected local publisher intake from an independently signed decision."""

import argparse
import json
import os
import re
import runpy
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy.exc import SQLAlchemyError

from app.common.credential_version_proof import canonical_statement
from app.common.secret_provider_contracts import SecretProviderError
from app.security.authority_files import read_authority_file
from scripts.devcontainer.inventory_enrollment_candidate import prepare_candidate
from scripts.devcontainer.inventory_enrollment_decision import verify_local_enrollment_decision

_LIMIT = 8192
_FIELDS = {'connection', 'provider', 'requester', 'review_event', 'public_pem', 'decision'}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate publisher intake field.')
        result[key] = value
    return result


def materialize_intake(raw: bytes, *, target: str, source: str, image: str, cluster: str, now: datetime) -> dict:
    if not 0 < len(raw) <= _LIMIT or not raw.isascii():
        raise ValueError('Invalid publisher intake packet.')
    packet = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(packet, dict) or set(packet) != _FIELDS:
        raise ValueError('Invalid publisher intake fields.')
    pin = read_authority_file(Path('/run/kaori/issuer-authority'), 'root.pub', max_bytes=65)
    if pin is None or re.fullmatch(rb'[a-f0-9]{64}\n?', pin) is None:
        raise ValueError('Deployment verification pin is unavailable.')
    target_args = dict(target=target, source=source, image=image, cluster=cluster, now=now)
    candidate = prepare_candidate(**target_args, **{name: packet[name] for name in _FIELDS - {'decision'}})
    return verify_local_enrollment_decision(
        candidate,
        packet['decision'],
        verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(pin.decode('ascii'))),
        **target_args,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('target', 'source', 'image', 'cluster'):
        parser.add_argument('--' + arg, required=True)
    args = parser.parse_args()
    if os.environ.get('APP_ENV') != 'development' or os.geteuid() != 1000:
        raise SystemExit('Publisher intake requires the local workspace identity.')
    try:
        launcher = Path(__file__).resolve().parents[2] / '.vscode' / 'automation-review.py'
        scope_loader = runpy.run_path(str(launcher))['read_inventory_scope']
        os.environ.update(scope_loader(launcher.with_name('automation-inventory-review.local.env')))
        with redirect_stdout(sys.stderr):
            from run import app

            with app.app_context():
                result = materialize_intake(sys.stdin.buffer.read(_LIMIT + 1), **vars(args), now=datetime.now(UTC))
    except (ValueError, OSError, SQLAlchemyError, SecretProviderError, RecursionError):
        raise SystemExit('Current publisher admission could not be verified.') from None
    sys.stdout.buffer.write(canonical_statement(result) + b'\n')


if __name__ == '__main__':
    main()
