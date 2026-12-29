"""Bounded public-only host/independent possession-job protocol.

Only a trusted installer/controller may launch the job in a private signer
namespace. Neither the web container nor any user supplies the signer input.
The host re-reads the exact committed challenge for every request. No token,
private key, arbitrary command or generic payload crosses this pipe.
"""

from __future__ import annotations

import os
import re
import sys
from datetime import UTC, datetime
from typing import BinaryIO

from app.access.scope_policy import CredentialIssuerScope
from app.secrets_pki.issuer_authority import resolve_deployment_authority
from scripts.devcontainer.issuer_custody import _expected
from scripts.devcontainer.managed_issuer_possession import sign_current_issuer_possession
from scripts.devcontainer.managed_issuer_protocol import _PENDING, _REQUEST, _RESULT, _deny, _digest, _frame, _write


def possession_job(challenge: str, reader: BinaryIO, writer: BinaryIO) -> None:
    """Isolated role; current signed deployment comes only from the protected RO mount."""
    if (
        os.getenv('APP_ENV') != 'development'
        or os.getenv('KAORI_MANAGED_POSSESSION_JOB') != '1'
        or re.fullmatch(r'[a-f0-9]{64}', challenge) is None
    ):
        raise _deny()

    def pending() -> dict:
        _write(writer, {'schema': _REQUEST, 'challenge_sha256': challenge})
        received = _frame(reader)
        if (
            received is None
            or set(received) != {'schema', 'bundle'}
            or received['schema'] != _PENDING
            or _digest(received['bundle']) != challenge
        ):
            raise _deny()
        return received['bundle']

    bundle = pending()
    expected = _expected(bundle)
    target = expected.target
    scope = CredentialIssuerScope(
        target.integration_instance_id,
        target.provider_key,
        target.provider_namespace,
        target.mount,
        target.deployment_ref,
    )

    def authority():
        return resolve_deployment_authority(scope, now=datetime.now(UTC))

    proof = sign_current_issuer_possession(bundle, read_pending=pending, read_authority=authority)
    _write(writer, {'schema': _RESULT, 'challenge_sha256': challenge, 'signature': proof})


def main() -> int:
    try:
        if len(sys.argv) != 2:
            raise _deny()
        possession_job(sys.argv[1], sys.stdin.buffer, sys.stdout.buffer)
        return 0
    except (ValueError, TypeError, KeyError, OSError, RuntimeError):
        print('MANAGED_POSSESSION_JOB=REFUSED; no automatic retry.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
