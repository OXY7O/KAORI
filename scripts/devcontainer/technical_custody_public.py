"""Standard-library-only host-side technical custody package contracts.

The native role child requalifies the cryptographic enrollment. No secret
material, provider authority or execution permission is represented here.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

TECHNICAL_PURPOSES = (
    'technical-appointment',
    'technical-dns-policy',
    'technical-dns',
    'technical-network',
    'technical-privilege',
    'technical-clock',
)
_SCHEMA = 'kaori.technical_witness.local_provision.v1'


def require(ok):
    if not ok:
        raise ValueError('Exact technical custody public package refused')


def purposes(runtime=False, technical=False):
    require(type(runtime) is bool and type(technical) is bool and not (runtime and technical))
    return TECHNICAL_PURPOSES if technical else ('admission', 'transition') if runtime else ('review', 'measurement')


def readback_schema(runtime=False, technical=False):
    purposes(runtime, technical)
    stem = 'technical_witness' if technical else 'runtime_authority' if runtime else 'worker_custody'
    return f'kaori.{stem}.local_provision.readback.v1'


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


@dataclass(frozen=True, slots=True, repr=False)
class PublicCustody:
    project: str
    cluster: str
    source: str
    image: str
    plan_fingerprint: str
    intake_sha256: str
    workloads: tuple[str, ...]
    roots: tuple[str, ...] = ()


def qualify_public_intake(raw, *, project, cluster, source, image, runtime=False, technical=True):
    pair = purposes(runtime, technical)
    require(type(raw) is bytes and 0 < len(raw) <= 16384)
    value = json.loads(raw)
    schema = readback_schema(runtime, technical).replace('.readback.v1', '.v1')
    require(
        type(value) is dict
        and _canonical(value) == raw
        and set(value)
        == {'schema', 'project', 'cluster', 'source', 'image', 'issued_at', 'expires_at', 'plan_fingerprint'}
        | {p + '_public_key' for p in pair}
    )
    require(
        value['schema'] == schema
        and (value['project'], value['cluster'], value['source'], value['image']) == (project, cluster, source, image)
    )
    require(
        re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is not None
        and str(UUID(cluster)) == cluster
        and re.fullmatch(r'[a-f0-9]{40}', source) is not None
        and re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None
        and re.fullmatch(r'[a-f0-9]{64}', value['plan_fingerprint']) is not None
    )
    issued, expires = (datetime.fromisoformat(value[k]) for k in ('issued_at', 'expires_at'))
    require(
        issued.utcoffset() == expires.utcoffset() == timedelta(0) and issued < expires <= issued + timedelta(minutes=15)
    )

    def workload_pin(pem):
        require(
            type(pem) is str
            and 0 < len(pem) <= 4096
            and pem.startswith('-----BEGIN PUBLIC KEY-----\n')
            and pem.endswith('-----END PUBLIC KEY-----\n')
        )
        encoded = ''.join(pem.splitlines()[1:-1])
        der = base64.b64decode(encoded, validate=True)
        require(base64.b64encode(der).decode('ascii') == encoded and 0 < len(der) <= 1024)
        return hashlib.sha256(der).hexdigest()

    workloads = tuple(workload_pin(value[p + '_public_key']) for p in pair)
    require(len(set(workloads)) == len(pair))
    return PublicCustody(
        project, cluster, source, image, value['plan_fingerprint'], hashlib.sha256(raw).hexdigest(), workloads
    )


def qualify_public_handoff(raw, proof, *, project, cluster, source, image, runtime=False, technical=True):
    intake = qualify_public_intake(
        raw, project=project, cluster=cluster, source=source, image=image, runtime=runtime, technical=technical
    )
    pair = purposes(runtime, technical)
    require(type(proof) is bytes and 0 < len(proof) <= 16384)
    value = json.loads(proof)
    require(
        type(value) is dict
        and _canonical(value) == proof
        and set(value)
        == {'schema', 'project', 'cluster', 'source', 'image', 'plan_fingerprint', 'intake_sha256', 'pins'}
        and value['schema'] == readback_schema(runtime, technical)
        and (
            value['project'],
            value['cluster'],
            value['source'],
            value['image'],
            value['plan_fingerprint'],
            value['intake_sha256'],
        )
        == (project, cluster, source, image, intake.plan_fingerprint, intake.intake_sha256)
    )
    pins = value['pins']
    require(
        type(pins) is dict
        and set(pins) == set(pair)
        and all(type(v) is str and re.fullmatch(r'[a-f0-9]{64}', v) is not None for v in pins.values())
        and len(set(pins.values())) == len(pair)
    )
    return PublicCustody(
        project,
        cluster,
        source,
        image,
        intake.plan_fingerprint,
        intake.intake_sha256,
        intake.workloads,
        tuple(pins[p] for p in pair),
    )
