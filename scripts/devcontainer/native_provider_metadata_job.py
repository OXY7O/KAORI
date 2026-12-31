"""Fixed warm public pin reader for one independently enrolled provider role."""

from __future__ import annotations

import json
import os
import sys
import time

from app.integrations.secrets_management.secrets_pki.providers.openbao import (
    native_provider_metadata_identity as identity,
)
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_metadata_session import NativeMetadataSession

FIELDS = {'project', 'purpose', 'cluster_id', 'expected_public_sha256', 'public_key', 'authority_ref'}


def main():
    if os.geteuid() != 1000 or sys.stdin.isatty() or sys.stdout.isatty():
        raise ValueError('Protected provider metadata job refused')
    session = NativeMetadataSession(acquire=identity.acquire_provider_metadata_token)
    exact = None
    deadline = time.monotonic() + 1200
    for _ in range(4096):
        raw = sys.stdin.buffer.readline(4097)
        if not raw:
            return
        if len(raw) > 4096 or not raw.endswith(b'\n') or time.monotonic() >= deadline:
            raise ValueError('Protected provider metadata job refused')
        value = json.loads(raw)
        if type(value) is not dict or set(value) != FIELDS or canonical(value) + b'\n' != raw:
            raise ValueError('Protected provider metadata job refused')
        if exact is None:
            exact = raw
        elif exact != raw:
            raise ValueError('Protected provider metadata scope changed')
        result = identity.read_provider_metadata(**value, acquire=session.acquire)
        print(canonical({'value': result}).decode('ascii'), flush=True)
    raise ValueError('Protected provider metadata job exhausted')


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: independent native provider metadata refused') from None
