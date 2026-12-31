"""Dependency-free public fresh native custody protocol for portable installer.

Actual native child independently qualifies RSA enrollment, signatures and
roles. The host only validates exact canonical public data and cross-cohort
identity, never substitutes for native proof. No Flask or cryptography import.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import UUID

from scripts.devcontainer.technical_custody_public import (
    PublicCustody,
    purposes,
    qualify_public_handoff,
    qualify_public_intake,
    readback_schema,
)

PENDING_FILE = 'fresh-custody-native-pending.json'
LEASE_FILE = 'fresh-custody-native-lease.json'
GROUP_FLAGS = ((False, False), (True, False), (False, True))
LIMIT = 8192
FLAGS = dict(execution_authorized=False, mutation_authorized=False, provider_registration_authorized=False)


def deny():
    return ValueError('Fresh native public pending cohort unqualified; preserve target')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


@dataclass(frozen=True, slots=True, repr=False)
class Binding:
    project: str
    cluster: str
    source: str
    image: str


@dataclass(frozen=True, slots=True, repr=False)
class PublicFreshCohort:
    binding: Binding
    raw_intakes: tuple[bytes, ...]
    intakes: tuple[PublicCustody, ...]
    preparation_time: datetime
    fingerprint: str


@dataclass(frozen=True, slots=True, repr=False)
class PendingRecord:
    cohort: PublicFreshCohort
    pins: tuple[tuple[tuple[str, str], ...], ...]


def valid(binding):
    return (
        type(binding) is Binding
        and re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', binding.project) is not None
        and str(UUID(binding.cluster)) == binding.cluster
        and re.fullmatch(r'[a-f0-9]{40}', binding.source) is not None
        and re.fullmatch(r'sha256:[a-f0-9]{64}', binding.image) is not None
    )


def qualify_cohort(binding, raw_intakes, now):
    try:
        if (
            not valid(binding)
            or type(raw_intakes) is not tuple
            or len(raw_intakes) != 3
            or now.utcoffset() != timedelta(0)
        ):
            raise deny()
        intakes = []
        for raw, (runtime, technical) in zip(raw_intakes, GROUP_FLAGS, strict=True):
            value = qualify_public_intake(raw, **asdict(binding), runtime=runtime, technical=technical)
            data = json.loads(raw)
            issued, expires = (datetime.fromisoformat(data[name]) for name in ('issued_at', 'expires_at'))
            if (
                issued.isoformat() != data['issued_at']
                or expires.isoformat() != data['expires_at']
                or not issued <= now < expires
            ):
                raise deny()
            intakes.append(value)
        if len({w for item in intakes for w in item.workloads}) != 10:
            raise deny()
        fingerprint = sha256(
            canonical(
                {
                    'schema': 'kaori.native_fresh_custody.cohort.v1',
                    'binding': asdict(binding),
                    'intakes': [{'sha256': row.intake_sha256, 'plan': row.plan_fingerprint} for row in intakes],
                    **FLAGS,
                }
            )
        ).hexdigest()
        return PublicFreshCohort(binding, raw_intakes, tuple(intakes), now, fingerprint)
    except Exception:
        raise deny() from None


def _read_pins(value, raw):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= LIMIT:
            raise deny()
        data = json.loads(raw)
        if (
            type(data) is not dict
            or canonical(data) != raw
            or set(data) != {'schema', 'binding', 'cohort_fingerprint', 'pins', *FLAGS}
            or data['schema'] != 'kaori.native_fresh_custody.pending.v1'
            or data['binding'] != asdict(value.binding)
            or data['cohort_fingerprint'] != value.fingerprint
            or any(data[k] is not False for k in FLAGS)
            or type(data['pins']) is not list
            or len(data['pins']) != 3
        ):
            raise deny()
        pins = []
        for group, (runtime, technical) in zip(data['pins'], GROUP_FLAGS, strict=True):
            if type(group) is not list or len(group) != len(purposes(runtime, technical)):
                raise deny()
            if any(
                type(row) is not list
                or len(row) != 2
                or type(row[0]) is not str
                or type(row[1]) is not str
                or re.fullmatch(r'[a-f0-9]{64}', row[1]) is None
                for row in group
            ):
                raise deny()
            converted = tuple(tuple(row) for row in group)
            if converted != tuple(sorted(converted)) or {row[0] for row in converted} != set(
                purposes(runtime, technical)
            ):
                raise deny()
            pins.append(converted)
        if len({pin for group in pins for _, pin in group}) != 10:
            raise deny()
        return tuple(pins)
    except Exception:
        raise deny() from None


def pending_record(value, raw):
    if (
        type(value) is not PublicFreshCohort
        or qualify_cohort(value.binding, value.raw_intakes, value.preparation_time) != value
    ):
        raise deny()
    _read_pins(value, raw)
    return canonical(
        {
            'schema': 'kaori.native_fresh_custody.pending_record.v1',
            'prepared_at': value.preparation_time.isoformat(),
            'intake_sha256': [item.intake_sha256 for item in value.intakes],
            'pending': json.loads(raw),
            **FLAGS,
        }
    )


def read_pending_record(binding, raw_intakes, record):
    try:
        if type(record) is not bytes or not 0 < len(record) <= LIMIT:
            raise deny()
        data = json.loads(record)
        if type(data) is not dict or canonical(data) != record:
            raise deny()
        now = datetime.fromisoformat(data['prepared_at'])
        value = qualify_cohort(binding, raw_intakes, now)
        pending = canonical(data['pending'])
        if pending_record(value, pending) != record:
            raise deny()
        return PendingRecord(value, _read_pins(value, pending))
    except Exception:
        raise deny() from None


def handoffs(record):
    value = record.cohort
    outputs = []
    for raw, intake, group, (runtime, technical) in zip(
        value.raw_intakes, value.intakes, record.pins, GROUP_FLAGS, strict=True
    ):
        proof = canonical(
            {
                'schema': readback_schema(runtime, technical),
                **asdict(value.binding),
                'plan_fingerprint': intake.plan_fingerprint,
                'intake_sha256': intake.intake_sha256,
                'pins': dict(group),
            }
        )
        qualify_public_handoff(raw, proof, **asdict(value.binding), runtime=runtime, technical=technical)
        outputs.append(proof)
    return tuple(outputs)
