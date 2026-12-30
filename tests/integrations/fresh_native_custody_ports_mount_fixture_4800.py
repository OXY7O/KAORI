"""Actual disposable intake/approval volume-subpath mount verification; fixture only."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from scripts import worker_custody_recovery as recovery
from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_ports as ports
from scripts.devcontainer import fresh_native_custody_records as records

BINDING = cohort.FreshCustodyBinding(
    'kaori-dev-fresh-vscode-' + 'a' * 16, '11111111-1111-4111-8111-111111111111', 'b' * 40, 'sha256:' + 'c' * 64
)
NOW = datetime(2026, 12, 31, 0, 0, tzinfo=UTC)


def prepare():
    root = Path('/fixture')
    raws = []
    for index in range(3):
        runtime, technical = index == 1, index == 2
        required = recovery.purposes(runtime, technical)
        keys = [rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key() for _ in required]
        plan = recovery.exact_plan(BINDING.project, BINDING.cluster, keys, runtime=runtime, technical=technical)
        raw = recovery.canonical(
            {
                'schema': recovery.schema(runtime, technical),
                **asdict(BINDING),
                'plan_fingerprint': plan.fingerprint,
                'issued_at': NOW.isoformat(),
                'expires_at': (NOW + timedelta(minutes=15)).isoformat(),
                **{
                    p + '_public_key': k.public_bytes(
                        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                    ).decode('ascii')
                    for p, k in zip(required, keys, strict=True)
                },
            }
        )
        target, subpath = ports._intake_target(BINDING, index)
        file = root / subpath
        file.parent.mkdir(parents=True, mode=0o755)
        file.write_bytes(raw)
        file.chmod(0o600)
        os.chown(file, 1000, 1000)
        raws.append(raw)
    prepared = cohort.prepare_fresh_custody_cohort(
        binding=BINDING,
        ports=cohort.FreshCustodyReadPorts(lambda: BINDING, lambda: tuple(raws), lambda: NOW, lambda: None),
    )
    key = Ed25519PrivateKey.generate()
    payload = {
        'schema': ports.SCHEMA,
        'binding': asdict(BINDING),
        'cohort_fingerprint': prepared.fingerprint,
        'decision': 'approve',
        'operation': 'prepare_fresh_custody_cohort',
        'issued_at': NOW.isoformat(),
        'expires_at': (NOW + timedelta(minutes=15)).isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
        'provider_registration_authorized': False,
    }
    directory = root / ports._approval_subpath(prepared)
    directory.mkdir(parents=True, mode=0o755)
    (directory / ports.APPROVAL_FILE).write_bytes(
        canonical_statement({'payload': payload, 'signature': key.sign(canonical_statement(payload)).hex()})
    )
    (directory / ports.APPROVAL_FILE).chmod(0o444)
    foreign = root / 'foreign'
    foreign.mkdir(mode=0o755)
    (foreign / 'intake.json').write_bytes(raws[0])
    (foreign / 'intake.json').chmod(0o600)
    os.chown(foreign / 'intake.json', 1000, 1000)
    catalog = root / 'catalog'
    catalog.mkdir()
    (catalog / 'owner.pub').write_bytes(key.public_key().public_bytes_raw())
    (catalog / 'owner.pub').chmod(0o444)
    claim = root / BINDING.project / records.PROVISION_CLAIM
    claim.write_bytes(records.provision_claim(asdict(BINDING), prepared.fingerprint))
    claim.chmod(0o600)
    os.chown(claim, 1000, 1000)
    print(
        json.dumps(
            [
                *ports.fresh_intake_mounts(BINDING),
                ports.fresh_approval_mount(prepared),
                ports.fresh_provision_claim_mount(prepared),
            ]
        )
    )


def check():
    raw = tuple(ports._read_protected_intake(BINDING, i) for i in range(3))
    prepared = cohort.prepare_fresh_custody_cohort(
        binding=BINDING,
        ports=cohort.FreshCustodyReadPorts(
            lambda: BINDING, lambda: raw, lambda: NOW + timedelta(seconds=1), lambda: None
        ),
    )
    folder = ports._require_approval_mount(prepared)
    wire = ports.read_authority_file(folder, ports.APPROVAL_FILE, max_bytes=ports.APPROVAL_LIMIT)
    key = Path('/fixture/owner.pub').read_bytes()
    ports._qualify_approval(wire, prepared, key, NOW + timedelta(seconds=1))
    if ports._read_provision_claim(prepared) != records.provision_claim(asdict(BINDING), prepared.fingerprint):
        raise ValueError('Claim not qualified')


if __name__ == '__main__':
    if len(sys.argv) != 3 or re.fullmatch(r'kaori-fresh-custody-mount-fixture-[a-f0-9]{12}', sys.argv[2]) is None:
        raise SystemExit('Disposable fixture only')
    ports.VOLUME = sys.argv[2]
    if sys.argv[1] == 'prepare':
        prepare()
    elif sys.argv[1] == 'read':
        check()
        print('FRESH_CUSTODY_PORT_MOUNTS=PASS; 3 intakes + signed owner receipt + claim')
    elif sys.argv[1] == 'refuse':
        try:
            check()
        except (ValueError, OSError):
            print('FRESH_CUSTODY_PORT_MOUNT_REFUSAL=PASS')
        else:
            raise RuntimeError('Foreign, writable or missing fixture mount accepted')
    else:
        raise SystemExit('Unknown fixture operation')
