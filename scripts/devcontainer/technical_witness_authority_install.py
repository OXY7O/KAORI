"""Read-only native qualification of six separately protected technical roles.

A provision readback is not an observer appointment or provider registration.
Only the exact purpose's workload is mounted; no signing, source approval,
public-root writing, provider observation or runtime authority is performed.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    TECHNICAL_WITNESS_CUSTODY_PURPOSES,
    acquire_worker_custody_token,
    worker_custody_contract,
)
from scripts.devcontainer.combined_native_witness_producer import NativePublicPin
from scripts.devcontainer.native_metadata_session import NativeMetadataSession
from scripts.devcontainer.technical_custody_public import qualify_public_handoff, require
from scripts.worker_custody_recovery import parse_intake

BASE = Path('/run/kaori/technical-witness-input')


def _read(name: str) -> bytes:
    require(name in ('intake.json', 'public-pins.json'))
    fd = os.open(BASE / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 1000
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1
            and 0 < info.st_size <= 16384
            and bool(os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY)
        )
        raw = stream.read(16385)
        require(len(raw) == info.st_size and os.fstat(stream.fileno()) == info)
        return raw


def qualify_technical_handoff(raw, proof, *, project, cluster, source, image):
    public = qualify_public_handoff(raw, proof, project=project, cluster=cluster, source=source, image=image)
    # Historical enrollment records are evaluated at issuance, not mistaken
    # for a fresh mutation permit. Native currentness is independently read.
    parsed = parse_intake(
        raw,
        project=project,
        cluster=cluster,
        source=source,
        image=image,
        now=datetime.fromisoformat(json.loads(raw)['issued_at']),
        technical=True,
    )
    require(
        parsed.intake_sha256 == public.intake_sha256
        and parsed.plan.fingerprint == public.plan_fingerprint
        and tuple(item.public_sha256 for item in parsed.plan.purposes) == public.workloads
    )
    return parsed, public


@dataclass(frozen=True, slots=True, repr=False)
class NativeTechnicalRoleReadback:
    purpose: str
    custody_fingerprint: str
    pin: NativePublicPin


def derive_native_pin(parsed, public, purpose):
    """Deterministic reference to exact native purpose, key version, workload."""
    roles = {p.purpose: p for p in parsed.plan.purposes}
    roots = dict(zip(TECHNICAL_WITNESS_CUSTODY_PURPOSES, public.roots, strict=True))
    require(purpose in roles and purpose in roots)
    authority, auth_mount, transit_mount, key = worker_custody_contract(public.project, purpose)
    public_key = bytes.fromhex(roots[purpose])
    ref = hashlib.sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.technical_custody_reference.v1',
                'project': public.project,
                'cluster': public.cluster,
                'purpose': purpose,
                'authority': authority,
                'auth_mount': auth_mount,
                'transit_mount': transit_mount,
                'key': key,
                'version': 1,
                'workload_sha256': roles[purpose].public_sha256,
                'public_key': public_key.hex(),
            }
        )
    ).hexdigest()
    return NativePublicPin(public_key, ref)


class NativeTechnicalMetadataSession(NativeMetadataSession):
    """Technical workload adapter over the credential-agnostic warm session."""

    def __init__(self, *, acquire=acquire_worker_custody_token, monotonic=time.monotonic):
        super().__init__(acquire=acquire, monotonic=monotonic)


def verify_native_technical_pin(
    purpose, *, project, cluster, source, image, read=_read, acquire=acquire_worker_custody_token
):
    require(purpose in TECHNICAL_WITNESS_CUSTODY_PURPOSES)
    raw, proof = read('intake.json'), read('public-pins.json')
    parsed, public = qualify_technical_handoff(raw, proof, project=project, cluster=cluster, source=source, image=image)
    roles = {p.purpose: p for p in parsed.plan.purposes}
    roots = dict(zip(TECHNICAL_WITNESS_CUSTODY_PURPOSES, public.roots, strict=True))
    root = bytes.fromhex(roots[purpose])
    transport, token = acquire(
        project=project, purpose=purpose, cluster_id=cluster, expected_public_sha256=roles[purpose].public_sha256
    )
    _require_current_cluster(transport, cluster_id=cluster)
    _, _, mount, key = worker_custody_contract(project, purpose)
    binding = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', cluster, '', mount, key, 1, hashlib.sha256(root).hexdigest()
    )
    status, response = transport._request(f'/v1/{mount}/keys/{key}', token=token)
    require(status == 200 and qualify_transit_public_key(response.get('data'), binding) == root)
    for other in ('review', 'measurement', 'admission', 'transition', *TECHNICAL_WITNESS_CUSTODY_PURPOSES):
        if other == purpose:
            continue
        _, _, other_mount, other_key = worker_custody_contract(project, other)
        status, _ = transport._request(f'/v1/{other_mount}/keys/{other_key}', token=token)
        require(status == 403)
    _require_current_cluster(transport, cluster_id=cluster)
    require(read('intake.json') == raw and read('public-pins.json') == proof)
    # The existing bounded nonrenewable native batch credential is kept only
    # in this isolated process; no signing or token output.
    pin = derive_native_pin(parsed, public, purpose)
    require(pin.public_key == root)
    return NativeTechnicalRoleReadback(purpose, hashlib.sha256(proof).hexdigest(), pin)


def verify_native_technical(purpose, *, project, cluster, source, image, read=_read):
    return verify_native_technical_pin(
        purpose, project=project, cluster=cluster, source=source, image=image, read=read
    ).custody_fingerprint


def serve_public_pin(purpose, *, project, cluster, source, image):
    require(not sys.stdin.isatty() and not sys.stdout.isatty())
    session = NativeTechnicalMetadataSession()
    deadline = time.monotonic() + 1200
    for _ in range(4096):
        raw = sys.stdin.buffer.readline(129)
        if not raw:
            return
        require(raw == b'{"op":"read"}\n' and time.monotonic() < deadline)
        value = verify_native_technical_pin(
            purpose, project=project, cluster=cluster, source=source, image=image, acquire=session.acquire
        )
        print(
            canonical_statement(
                {
                    'value': {
                        'public_key': value.pin.public_key.hex(),
                        'authority_ref': value.pin.authority_ref,
                        'custody_fingerprint': value.custody_fingerprint,
                    }
                }
            ).decode('ascii'),
            flush=True,
        )
    raise ValueError('Bounded technical metadata session exhausted')


def main():
    try:
        require(
            os.geteuid() == 1000
            and (
                len(sys.argv) == 6 or (len(sys.argv) == 7 and sys.argv[-1] in ('--public-pin', '--public-pin-session'))
            )
        )
        purpose, project, cluster, source, image = sys.argv[1:6]
        if len(sys.argv) == 7 and sys.argv[-1] == '--public-pin-session':
            return serve_public_pin(purpose, project=project, cluster=cluster, source=source, image=image)
        record = verify_native_technical_pin(purpose, project=project, cluster=cluster, source=source, image=image)
        print('TECHNICAL_CUSTODY_NATIVE_READBACK=' + record.custody_fingerprint)
        if len(sys.argv) == 7:
            print('TECHNICAL_CUSTODY_NATIVE_PIN=' + record.pin.public_key.hex() + ':' + record.pin.authority_ref)
    except Exception:
        raise SystemExit(
            'ABORT: exact technical custody readback refused. Preserve target; no automatic retry.'
        ) from None


if __name__ == '__main__':
    main()
