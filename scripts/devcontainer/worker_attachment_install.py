"""Public worker authority root installation from completed native custody.

Only the scoped portable deployment owner may call this after fresh native
metadata qualification. Historical intake proves the completed setup, never
a new recovery approval or runtime admission. No private key enters writer.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import cast

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_worker_custody_token,
    worker_custody_contract,
)
from scripts.devcontainer.issuer_receipt import _write_once_public_receipt
from scripts.devcontainer.worker_authority_delivery import _open_writer, _pin_readback
from scripts.worker_custody_recovery import canonical, parse_intake

BASE = Path('/run/kaori/worker-attachment-input')


def require(condition: bool) -> None:
    if not condition:
        raise ValueError('Worker public attachment context unqualified; preserve target.')


@dataclass(frozen=True, slots=True)
class CompletedCustody:
    project: str
    cluster: str
    source: str
    image: str
    plan_fingerprint: str
    intake_sha256: str
    handoff_sha256: str
    review_root: bytes = field(repr=False)
    measurement_root: bytes = field(repr=False)
    execution_authorized: bool = field(default=False, init=False)


def qualify_completed_handoff(
    intake: bytes,
    handoff: bytes,
    *,
    project: str,
    cluster: str,
    source: str,
    image: str,
) -> CompletedCustody:
    """Validate the historical completed intake and bound public output."""
    try:
        require(
            type(intake) is bytes and type(handoff) is bytes and 0 < len(intake) <= 16384 and 0 < len(handoff) <= 16384
        )
        packet = json.loads(intake)
        require(type(packet) is dict and type(packet.get('issued_at')) is str)
        historical = parse_intake(
            intake,
            project=project,
            cluster=cluster,
            source=source,
            image=image,
            now=datetime.fromisoformat(cast(str, packet['issued_at'])),
        )
        output = json.loads(handoff)
        require(
            type(output) is dict
            and canonical(output) == handoff
            and set(output)
            == {'schema', 'project', 'cluster', 'source', 'image', 'plan_fingerprint', 'intake_sha256', 'pins'}
            and output['schema'] == 'kaori.worker_custody.local_provision.readback.v1'
            and (output['project'], output['cluster'], output['source'], output['image'])
            == (project, cluster, source, image)
            and output['plan_fingerprint'] == historical.plan.fingerprint
            and output['intake_sha256'] == historical.intake_sha256
        )
        pins = output['pins']
        require(
            type(pins) is dict
            and set(pins) == {'review', 'measurement'}
            and pins['review'] != pins['measurement']
            and all(type(pin) is str and re.fullmatch(r'[a-f0-9]{64}', pin) for pin in pins.values())
        )
        pins = cast(dict[str, str], pins)
        return CompletedCustody(
            project,
            cluster,
            source,
            image,
            historical.plan.fingerprint,
            historical.intake_sha256,
            hashlib.sha256(handoff).hexdigest(),
            bytes.fromhex(pins['review']),
            bytes.fromhex(pins['measurement']),
        )
    except (TypeError, KeyError, ValueError, AttributeError, RuntimeError):
        raise ValueError('Completed custody handoff unqualified.') from None


def _read_public(name: str) -> bytes:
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
        require(len(raw) == info.st_size)
        return raw


def read_context(project: str, cluster: str, source: str, image: str) -> CompletedCustody:
    return qualify_completed_handoff(
        _read_public('intake.json'),
        _read_public('public-pins.json'),
        project=project,
        cluster=cluster,
        source=source,
        image=image,
    )


def install_public_roots(pins: CompletedCustody, *, context_current: Callable[[], bool]) -> None:
    """Initialize only empty actual authority volume; never repair partial state."""
    require(
        type(pins) is CompletedCustody
        and pins.review_root != pins.measurement_root
        and len(pins.review_root) == len(pins.measurement_root) == 32
        and context_current() is True
    )
    fd = _open_writer(pins.project)
    try:
        require(not os.listdir(fd))

        def check() -> None:
            require(context_current() is True)

        for name, pin in (('root.pub', pins.review_root), ('runtime-root.pub', pins.measurement_root)):
            check()
            expected = pin.hex().encode('ascii') + b'\n'
            require(_write_once_public_receipt(fd, name, expected, check) == expected)
        _pin_readback(fd, pins.review_root, pins.measurement_root)
        require(set(os.listdir(fd)) == {'root.pub', 'runtime-root.pub'})
        check()
    finally:
        os.close(fd)


def verify_native_metadata(pins: CompletedCustody, purpose: str) -> None:
    """Fresh actual purpose login, exact metadata, opposite-purpose read denied."""
    require(purpose in ('review', 'measurement'))
    intake = json.loads(_read_public('intake.json'))
    public = serialization.load_pem_public_key(intake[purpose + '_public_key'].encode('ascii'))
    require(isinstance(public, rsa.RSAPublicKey))
    digest = hashlib.sha256(
        public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    ).hexdigest()
    transport, token = acquire_worker_custody_token(
        project=pins.project, purpose=purpose, cluster_id=pins.cluster, expected_public_sha256=digest
    )
    _require_current_cluster(transport, cluster_id=pins.cluster)
    _, _, mount, key = worker_custody_contract(pins.project, purpose)
    root = pins.review_root if purpose == 'review' else pins.measurement_root
    binding = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', pins.cluster, '', mount, key, 1, hashlib.sha256(root).hexdigest()
    )
    status, reply = transport._request('/v1/' + mount + '/keys/' + key, token=token)
    require(status == 200 and qualify_transit_public_key(reply.get('data'), binding) == root)
    other = 'measurement' if purpose == 'review' else 'review'
    _, _, other_mount, other_key = worker_custody_contract(pins.project, other)
    status, _ = transport._request('/v1/' + other_mount + '/keys/' + other_key, token=token)
    require(status == 403)
    del token
    require(read_context(pins.project, pins.cluster, pins.source, pins.image) == pins)


def main() -> None:
    try:
        require(len(sys.argv) == 6)
        action, project, cluster, source, image = sys.argv[1:]
        pins = read_context(project, cluster, source, image)
        if action in ('review', 'measurement'):
            require(os.geteuid() == 1000)
            verify_native_metadata(pins, action)
            print('WORKER_CUSTODY_METADATA_' + action.upper() + '=PASS')
        elif action == 'install-roots':
            require(os.geteuid() == 0)
            install_public_roots(pins, context_current=lambda: read_context(project, cluster, source, image) == pins)
            print('WORKER_PUBLIC_ROOTS_INSTALL=PASS; no runtime authority')
        elif action == 'readback':
            from app.security.authority_files import read_authority_file

            path = Path('/run/kaori/automation-worker-authority')
            require(
                read_authority_file(path, 'root.pub') == pins.review_root.hex().encode('ascii') + b'\n'
                and read_authority_file(path, 'runtime-root.pub') == pins.measurement_root.hex().encode('ascii') + b'\n'
            )
            print('WORKER_PUBLIC_ROOTS_RO_READBACK=PASS')
        else:
            raise ValueError
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: worker public attachment incomplete. Preserve target; no automatic retry.') from None


if __name__ == '__main__':
    main()
