"""Real Docker volume-subpath receipt delivery fixture. Disposable only."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

if sys.argv[1:] != ['host']:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.credential_version_proof import canonical_statement
    from scripts import worker_custody_recovery as recovery
    from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
    from scripts.devcontainer import fresh_native_custody_delivery as delivery
    from scripts.devcontainer import fresh_native_custody_ports as ports

    BINDING = cohort.FreshCustodyBinding(
        'kaori-dev-fresh-vscode-' + 'a' * 16, '11111111-1111-4111-8111-111111111111', 'b' * 40, 'sha256:' + 'c' * 64
    )

NOW = datetime(2026, 12, 31, 0, 0, tzinfo=UTC)
MODULE = 'tests.integrations.fresh_native_custody_delivery_mount_fixture_4800'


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
        _, subpath = ports._intake_target(BINDING, index)
        file = root / subpath
        file.parent.mkdir(parents=True, mode=0o755)
        file.write_bytes(raw)
        file.chmod(0o600)
        os.chown(file, 1000, 1000)
        raws.append(raw)
    value = cohort.prepare_fresh_custody_cohort(
        binding=BINDING,
        ports=cohort.FreshCustodyReadPorts(lambda: BINDING, lambda: tuple(raws), lambda: NOW, lambda: None),
    )
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes_raw().hex().encode('ascii') + bytes([10])
    for name, content in (
        ('root.pub', public),
        ('foreign.pub', public),
        ('wrong.pub', Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex().encode('ascii') + bytes([10])),
    ):
        file = Path('/pin-fixture') / name
        file.write_bytes(content)
        file.chmod(0o444)
    payload = {
        'schema': ports.SCHEMA,
        'binding': asdict(BINDING),
        'cohort_fingerprint': value.fingerprint,
        'decision': 'approve',
        'operation': 'prepare_fresh_custody_cohort',
        'issued_at': NOW.isoformat(),
        'expires_at': (NOW + timedelta(minutes=15)).isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
        'provider_registration_authorized': False,
    }
    directory = root / ports._approval_subpath(value)
    directory.parent.mkdir(parents=True, mode=0o700)
    os.chown(directory.parent, 1000, 1000)
    wire = canonical_statement({'payload': payload, 'signature': key.sign(canonical_statement(payload)).hex()})
    print(
        json.dumps(
            {
                'wire': wire.decode('ascii'),
                'intakes': ports.fresh_intake_mounts(BINDING),
                'parent': delivery.fresh_approval_parent_mount(BINDING),
                'writer': delivery.fresh_approval_writer_mount(value),
                'reader': ports.fresh_approval_mount(value),
                'pin': delivery.installed_owner_pin_mount(BINDING),
                'fingerprint': value.fingerprint,
            }
        )
    )


def operate(mode):
    if mode == 'create':
        wire = sys.stdin.buffer.read(4097)
        return delivery.prepare_approval_generation(BINDING, wire, read_binding=lambda: BINDING, clock=lambda: NOW)
    if mode == 'write':
        wire = sys.stdin.buffer.read(4097)
        return delivery.publish_owner_approval(BINDING, wire, read_binding=lambda: BINDING, clock=lambda: NOW)
    if mode == 'read':
        return delivery.read_delivered_approval(BINDING, read_binding=lambda: BINDING, clock=lambda: NOW)
    raise ValueError('Unknown disposable operation')


def host():
    suffix = uuid4().hex[:12]
    state = 'kaori-fresh-custody-delivery-state-' + suffix
    pin = 'kaori-fresh-custody-delivery-pin-' + suffix
    root = Path(__file__).resolve().parents[2]
    owned = []
    try:
        for volume in (state, pin):
            subprocess.run(
                ['docker', 'volume', 'create', '--label', 'kaori.qa.disposable=' + suffix, volume],
                check=True,
                stdout=subprocess.DEVNULL,
                timeout=15,
            )
            owned.append(volume)

        def run(mode, mounts, data=b'', refuse=False):
            args = [
                'docker',
                'run',
                '--rm',
                '--pull',
                'never',
                '--network',
                'none',
                '--user',
                '0:0',
                '-i',
                '-v',
                str(root) + ':/work:ro',
                '-w',
                '/work',
            ]
            for mount in mounts:
                args.extend(['--mount', mount])
            args.extend(['kaori-qa-operator-console-ui:local', 'python', '-B', '-m', MODULE, mode, state, pin])
            result = subprocess.run(args, input=data, capture_output=True, timeout=120)
            if result.returncode != 0:
                raise RuntimeError(
                    'Disposable fixture operation failed: ' + mode + ' ' + result.stderr.decode()[-1000:]
                )
            if refuse and result.stdout.strip() != b'FRESH_APPROVAL_DELIVERY_REFUSED=PASS':
                raise RuntimeError('Expected explicit receipt refusal')
            return result.stdout

        packet = json.loads(
            run(
                'prepare',
                [
                    f'type=volume,source={state},target=/fixture,volume-nocopy',
                    f'type=volume,source={pin},target=/pin-fixture,volume-nocopy',
                ],
            )
        )
        wire = packet['wire'].encode('ascii')
        intakes = packet['intakes']
        writer, reader, public = (packet[name] for name in ('writer', 'reader', 'pin'))
        parent = packet['parent']
        run('refuse-create', [*intakes, parent + ',readonly', public], wire, refuse=True)
        run('refuse-create', [*intakes, parent, public], wire + b' ', refuse=True)
        if run('create', [*intakes, parent, public], wire).decode().strip() != packet['fingerprint']:
            raise RuntimeError('Creation exact fingerprint mismatch')
        run('refuse-create', [*intakes, parent, public], wire, refuse=True)
        print('FRESH_APPROVAL_DELIVERY_GENERATION=PASS; replay and unqualified parent refused')
        # Wrong subpath and writable pin cannot qualify; no writer succeeds before exact readback.
        for mounts, label in (
            ([*intakes, writer, public.replace('root.pub', 'foreign.pub')], 'foreign-pin-file'),
            ([*intakes, writer, public.removesuffix(',readonly')], 'writable-pin'),
            ([intakes[0].removesuffix(',readonly'), *intakes[1:], writer, public], 'writable-intake'),
            ([*intakes, writer + ',readonly', public], 'readonly-writer'),
            ([*intakes, writer], 'missing-pin'),
        ):
            run('refuse-write', mounts, wire, refuse=True)
            print('FRESH_APPROVAL_DELIVERY_NEGATIVE=PASS; ' + label)
        if run('write', [*intakes, writer, public], wire).decode().strip() != packet['fingerprint']:
            raise RuntimeError('Writer exact fingerprint mismatch')
        print('FRESH_APPROVAL_DELIVERY_WRITER=PASS')
        if run('read', [*intakes, reader, public]).decode().strip() != packet['fingerprint']:
            raise RuntimeError('Read-only receipt fingerprint mismatch')
        print('FRESH_APPROVAL_DELIVERY_INDEPENDENT_READBACK=PASS')
        run('refuse-write', [*intakes, writer, public], wire, refuse=True)
        run('refuse-read', [*intakes, reader.removesuffix(',readonly'), public], refuse=True)
        print('FRESH_APPROVAL_DELIVERY_REPLAY_AND_WRITABLE_READER_REFUSED=PASS')
    finally:
        for volume in owned:
            label = subprocess.check_output(
                ['docker', 'volume', 'inspect', '--format', '{{index .Labels "kaori.qa.disposable"}}', volume],
                text=True,
                timeout=15,
            ).strip()
            if label != suffix:
                raise RuntimeError('Disposable cleanup ownership mismatch')
            subprocess.run(['docker', 'volume', 'rm', volume], check=True, stdout=subprocess.DEVNULL, timeout=15)
        print('FRESH_APPROVAL_DELIVERY_DISPOSABLE_CLEANUP=PASS')


if __name__ == '__main__':
    if sys.argv[1:] == ['host']:
        host()
    else:
        if (
            len(sys.argv) != 4
            or re.fullmatch(r'kaori-fresh-custody-delivery-state-[a-f0-9]{12}', sys.argv[2]) is None
            or sys.argv[3] != sys.argv[2].replace('-state-', '-pin-')
        ):
            raise SystemExit('Disposable fixture only')
        ports.VOLUME = sys.argv[2]
        delivery._issuer_volume = lambda binding: sys.argv[3]
        mode = sys.argv[1]
        if mode == 'prepare':
            prepare()
        elif mode.startswith('refuse-'):
            try:
                operate(mode.removeprefix('refuse-'))
            except (ValueError, OSError):
                print('FRESH_APPROVAL_DELIVERY_REFUSED=PASS')
            else:
                raise RuntimeError('Unqualified fixture accepted')
        else:
            print(operate(mode))
