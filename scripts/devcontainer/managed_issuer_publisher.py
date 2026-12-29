"""Networkless public-evidence verifier/publisher job for the trusted host controller.

No provider connection, key, token, decision, or generic signing operation. The
only input is bounded canonical public JSON; mount read-only for readback and
qualification and read-write only for the existing immutable publisher.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer.issuer_custody import (
    _authority_directory,
    install_custody,
    make_custody_payload,
    published_possession_digest,
)
from scripts.devcontainer.issuer_receipt import _read_public_install_file

_SCHEMA = 'kaori.issuer.publisher.v1'
_DIRECTORY = Path('/run/kaori/issuer-authority')
_LIMIT = 65536


def _deny() -> ValueError:
    return ValueError('Managed publisher packet refused; preserve evidence.')


def _pin(directory: Path) -> str:
    fd = _authority_directory(directory)
    try:
        raw = _read_public_install_file(fd, 'root.pub', 66).decode('ascii').strip()
        if re.fullmatch(r'[a-f0-9]{64}', raw) is None:
            raise _deny()
        return sha256(bytes.fromhex(raw)).hexdigest()
    finally:
        os.close(fd)


def process_packet(packet: dict, directory: Path, *, now: datetime) -> dict:
    if not isinstance(packet, dict) or packet.get('schema') != _SCHEMA:
        raise _deny()
    mode = packet.get('operation')
    fields = {'schema', 'operation', 'bundle'}
    if mode == 'qualify':
        fields.add('signature')
    elif mode == 'install':
        fields.update(('signature', 'approved', 'signed'))
    elif mode != 'readback':
        raise _deny()
    if set(packet) != fields or len(canonical_statement(packet)) > _LIMIT:
        raise _deny()
    bundle = packet['bundle']
    if not isinstance(bundle, dict):
        raise _deny()
    pin = _pin(directory)
    if mode == 'readback':
        result = {'digest': published_possession_digest(bundle, directory, now=now)}
    elif mode == 'qualify':
        result = {'payload': make_custody_payload(bundle, packet['signature'], directory, now=now)}
    else:
        result = {
            'digest': install_custody(
                bundle,
                packet['signature'],
                packet['approved'],
                canonical_statement(packet['signed']),
                directory,
                now=now,
            )
        }
    if _pin(directory) != pin:
        raise _deny()
    return {'schema': 'kaori.issuer.publisher_result.v1', 'root_pin_sha256': pin, **result}


def main() -> int:
    try:
        if os.geteuid() != 0 or os.getenv('KAORI_MANAGED_ISSUER_PUBLIC_JOB') != '1':
            raise _deny()
        raw = sys.stdin.buffer.read(_LIMIT + 1)
        if not 0 < len(raw) <= _LIMIT:
            raise _deny()
        packet = json.loads(raw)
        if canonical_statement(packet) != raw:
            raise _deny()
        fd = _authority_directory(_DIRECTORY)
        try:
            read_only = bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY)
        finally:
            os.close(fd)
        if read_only != (packet.get('operation') in ('readback', 'qualify')):
            raise _deny()
        sys.stdout.buffer.write(canonical_statement(process_packet(packet, _DIRECTORY, now=datetime.now(UTC))))
        return 0
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        print('MANAGED_ISSUER_PUBLISHER=REFUSED; preserve evidence.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
