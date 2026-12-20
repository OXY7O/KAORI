"""Offline preflight for activating an already enrolled inventory publisher."""

from __future__ import annotations

import argparse
import hmac
import json
import os
import stat
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from scripts.inventory_native_enrollment import verify_completed_local_enrollment


def read_protected(root: Path, name: str, mode: int, *, size: int = 32768) -> tuple[bytes, datetime]:
    if not name or '/' in name or name in ('.', '..'):
        raise ValueError('Invalid protected receipt name.')
    fd = os.open(root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 1000
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != mode
            or not 0 < info.st_size <= size
            or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
        ):
            raise ValueError('Publisher receipt is not protected.')
        raw = stream.read(size + 1)
        if len(raw) != info.st_size:
            raise ValueError('Publisher receipt changed.')
        return raw, datetime.fromtimestamp(info.st_mtime, UTC)


def activation_inputs(
    state: Path,
    *,
    target: str,
    source: str,
    tooling: str,
    image: str,
    cluster: str,
    public_pem: str,
    now: datetime,
) -> dict:
    """Resolve exact completed enrollment only; do not start or authorize a writer."""
    if os.path.lexists(state / 'local-inventory-enrollment.pending'):
        raise ValueError('Preserve pending publisher enrollment for audit.')
    try:
        raw, _ = read_protected(state, 'local-inventory-enrollment-admission.json', 0o444)
        staged, _ = read_protected(state, 'local-inventory-enrollment-staged', 0o444, size=512)
        digest = sha256(raw).hexdigest()
        # The portable staging writer and recovery reader both use this order.
        expected_stage = f'{source} {tooling} {cluster} {image} {digest}\n'.encode('ascii')
        if not hmac.compare_digest(staged, expected_stage):
            raise ValueError()
        receipt, recorded_at = read_protected(state, f'local-inventory-enrollment-{digest}.verified', 0o600, size=512)
        reference, enrolled_key = verify_completed_local_enrollment(
            raw,
            receipt,
            target=target,
            source=source,
            original_image=image,
            cluster=cluster,
            recorded_at=recorded_at,
            now=now,
            pending=False,
        )
        if not hmac.compare_digest(public_pem.encode('ascii'), enrolled_key.encode('ascii')):
            raise ValueError()
    except (OSError, ValueError, KeyError) as exc:
        raise ValueError('Completed enrollment, exact image and publisher public key are required.') from exc
    return {
        'schema': 'kaori.inventory.publisher.local_activation_inputs.v1',
        'target': target,
        'installed_source': source,
        'enrollment_image': image,
        'enrollment_sha256': digest,
        'scope': {'connection': reference.connection_id, 'provider_id': reference.provider_id, 'cluster': cluster},
        'publisher_public_sha256': sha256(public_pem.encode('ascii')).hexdigest(),
        'publication_authorized': False,
        'execution_authorized': False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('target', 'source', 'tooling', 'image', 'cluster'):
        parser.add_argument('--' + name, required=True)
    args = parser.parse_args()
    if os.getuid() != 1000:
        raise SystemExit('Local activation preflight requires the private state reader.')
    state = Path('/kaori-state') / args.target
    try:
        if not state.is_dir() or state.is_symlink() or '/' in args.target or args.target in ('.', '..'):
            raise ValueError('Invalid existing state directory.')
        pem = sys.stdin.buffer.read(1025)
        if not 0 < len(pem) <= 1024 or not pem.startswith(b'-----BEGIN PUBLIC KEY-----\n'):
            raise ValueError('Public key unavailable.')
        result = activation_inputs(state, **vars(args), public_pem=pem.decode('ascii'), now=datetime.now(UTC))
    except (ValueError, OSError):
        print('PUBLISHER_ACTIVATION_PREFLIGHT=NO_MATCHING_COMPLETED_ENROLLMENT', file=sys.stderr)
        return 42
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
