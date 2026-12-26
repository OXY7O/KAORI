"""Attach only the two independently provisioned runtime decision root pins.

Existing review/measurement custody remains immutable. The private supervisor
first verifies native purpose metadata under isolated workload identities.
The root writer receives only public handoffs, never a signing identity.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import cast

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
from scripts.devcontainer.worker_attachment_install import CompletedCustody, read_context, require
from scripts.devcontainer.worker_authority_delivery import _open_writer, _pin_readback, _read_public_install_file
from scripts.worker_custody_recovery import canonical, parse_intake

BASE = Path('/run/kaori/runtime-authority-input')
DEST = '/run/kaori/automation-worker-authority'
ROOTS = {'admission': 'runtime-admission-root.pub', 'transition': 'transition-root.pub'}


@dataclass(frozen=True, slots=True, repr=False)
class RuntimeAuthorityPins:
    project: str
    cluster: str
    source: str
    image: str
    intake_sha256: str
    handoff_sha256: str
    admission_root: bytes
    transition_root: bytes
    admission_identity: str
    transition_identity: str


def qualify_runtime_handoff(
    intake: bytes, handoff: bytes, *, project: str, cluster: str, source: str, image: str
) -> RuntimeAuthorityPins:
    require(type(intake) is bytes and type(handoff) is bytes and 0 < len(intake) <= 16384 and 0 < len(handoff) <= 16384)
    raw = json.loads(intake)
    parsed = parse_intake(
        intake,
        project=project,
        cluster=cluster,
        source=source,
        image=image,
        now=datetime.fromisoformat(raw['issued_at']),
        runtime=True,
    )
    out = json.loads(handoff)
    require(
        type(out) is dict
        and canonical(out) == handoff
        and set(out) == {'schema', 'project', 'cluster', 'source', 'image', 'plan_fingerprint', 'intake_sha256', 'pins'}
        and out['schema'] == 'kaori.runtime_authority.local_provision.readback.v1'
        and (out['project'], out['cluster'], out['source'], out['image']) == (project, cluster, source, image)
        and out['plan_fingerprint'] == parsed.plan.fingerprint
        and out['intake_sha256'] == parsed.intake_sha256
    )
    pins = out['pins']
    require(
        type(pins) is dict
        and set(pins) == set(ROOTS)
        and len(set(pins.values())) == 2
        and all(type(v) is str and re.fullmatch(r'[a-f0-9]{64}', v) for v in pins.values())
    )
    pins = cast(dict[str, str], pins)
    return RuntimeAuthorityPins(
        project,
        cluster,
        source,
        image,
        parsed.intake_sha256,
        hashlib.sha256(handoff).hexdigest(),
        bytes.fromhex(pins['admission']),
        bytes.fromhex(pins['transition']),
        parsed.plan.purposes[0].public_sha256,
        parsed.plan.purposes[1].public_sha256,
    )


def _read(name: str) -> bytes:
    import stat

    require(name in ('intake.json', 'public-pins.json'))
    fd = os.open(BASE / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(f.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 1000
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1
            and 0 < info.st_size <= 16384
            and bool(os.fstatvfs(f.fileno()).f_flag & os.ST_RDONLY)
        )
        raw = f.read(16385)
        require(len(raw) == info.st_size and os.fstat(f.fileno()) == info)
        return raw


def runtime_context(project: str, cluster: str, source: str, image: str) -> RuntimeAuthorityPins:
    return qualify_runtime_handoff(
        _read('intake.json'), _read('public-pins.json'), project=project, cluster=cluster, source=source, image=image
    )


def verify_native_runtime(pins: RuntimeAuthorityPins, purpose: str) -> None:
    require(purpose in ROOTS)
    root = pins.admission_root if purpose == 'admission' else pins.transition_root
    identity = pins.admission_identity if purpose == 'admission' else pins.transition_identity
    transport, token = acquire_worker_custody_token(
        project=pins.project, purpose=purpose, cluster_id=pins.cluster, expected_public_sha256=identity
    )
    _require_current_cluster(transport, cluster_id=pins.cluster)
    _, _, mount, key = worker_custody_contract(pins.project, purpose)
    binding = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', pins.cluster, '', mount, key, 1, hashlib.sha256(root).hexdigest()
    )
    status, response = transport._request(f'/v1/{mount}/keys/{key}', token=token)
    require(status == 200 and qualify_transit_public_key(response.get('data'), binding) == root)
    for other in ('review', 'measurement', 'admission', 'transition'):
        if other == purpose:
            continue
        _, _, m, k = worker_custody_contract(pins.project, other)
        status, _ = transport._request(f'/v1/{m}/keys/{k}', token=token)
        require(status == 403)
    require(runtime_context(pins.project, pins.cluster, pins.source, pins.image) == pins)


def install_runtime_roots(
    pins: RuntimeAuthorityPins, old: CompletedCustody, *, context_current: Callable[[], bool]
) -> None:
    require(
        type(pins) is RuntimeAuthorityPins
        and type(old) is CompletedCustody
        and (pins.project, pins.cluster, pins.image) == (old.project, old.cluster, old.image)
        and len({pins.admission_root, pins.transition_root, old.review_root, old.measurement_root}) == 4
        and all(
            len(value) == 32
            for value in (pins.admission_root, pins.transition_root, old.review_root, old.measurement_root)
        )
        and context_current() is True
    )
    fd = _open_writer(pins.project)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)

        def current():
            require(context_current() is True)
            _pin_readback(fd, old.review_root, old.measurement_root)

        current()
        previous = set(os.listdir(fd))
        require(not previous.intersection(ROOTS.values()))
        for purpose, value in (('admission', pins.admission_root), ('transition', pins.transition_root)):
            current()
            raw = value.hex().encode('ascii') + b'\n'
            require(_write_once_public_receipt(fd, ROOTS[purpose], raw, current) == raw)
            require(_read_public_install_file(fd, ROOTS[purpose], 65) == raw)
        require(set(os.listdir(fd)) == previous | set(ROOTS.values()))
        current()
    finally:
        os.close(fd)


def main():
    require(len(sys.argv) == 7)
    action, project, cluster, source, image, old_source = sys.argv[1:]
    require(os.geteuid() == (1000 if action in ROOTS or action == 'readback' else 0))
    pins = runtime_context(project, cluster, source, image)
    if action in ROOTS:
        verify_native_runtime(pins, action)
    elif action == 'install-roots':
        old = read_context(project, cluster, old_source, image)
        install_runtime_roots(
            pins,
            old,
            context_current=lambda: (
                runtime_context(project, cluster, source, image) == pins
                and read_context(project, cluster, old_source, image) == old
            ),
        )
    elif action == 'readback':
        from app.security.authority_files import read_authority_file

        old = read_context(project, cluster, old_source, image)
        roots = {
            'root.pub': old.review_root,
            'runtime-root.pub': old.measurement_root,
            'runtime-admission-root.pub': pins.admission_root,
            'transition-root.pub': pins.transition_root,
        }
        require(os.geteuid() == 1000 and os.statvfs(DEST).f_flag & os.ST_RDONLY != 0 and len(set(roots.values())) == 4)
        require(
            all(
                read_authority_file(Path(DEST), name) == value.hex().encode('ascii') + bytes([10])
                for name, value in roots.items()
            )
        )
    else:
        raise ValueError()
    print('RUNTIME_AUTHORITY_' + action.upper() + '=PASS')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Runtime authority attachment refused; preserve target.') from None
