"""Disposable real Docker volume mount fixture; no production source or signer.

Prepare writes only synthetic public data. Separate writer/reader processes
receive no private keys and the reader uses actual read-only volume mount.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts import worker_custody_recovery as recovery
from scripts.devcontainer import combined_native_installation_delivery as delivery
from scripts.devcontainer import combined_native_installation_package as package
from scripts.devcontainer.combined_native_witness_custody import _ROLE_PURPOSES
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope
from scripts.devcontainer.portable_technical_witness_install import CompletedTechnicalCustody, PriorCustody
from scripts.devcontainer.provision_native_startup import plan_technical_witness_enrollment

_SCOPE = NativeWitnessScope(
    'kaori-dev-fresh-vscode-' + 'a' * 16,
    '11111111-1111-4111-8111-111111111111',
    'a' * 40,
    'sha256:' + 'b' * 64,
    2,
    'c' * 64,
    'sha256:' + 'd' * 64,
)
_NOW = datetime(2026, 12, 29, 16, 30, tzinfo=UTC)
_END = _NOW + timedelta(minutes=15)


def ports(data):
    raw, proof = bytes.fromhex(data['intake']), bytes.fromhex(data['proof'])
    root = bytes.fromhex(data['root'])
    excluded = tuple(bytes.fromhex(k) for k in data['excluded'])
    pins = dict(package.custody_pins(_SCOPE, raw, proof))
    prior = PriorCustody(
        tuple(sha256(('prior-workload:' + str(i)).encode()).hexdigest() for i in range(4)),
        tuple(k.hex() for k in excluded),
    )
    snapshot = CompletedTechnicalCustody(
        _SCOPE.source,
        raw,
        proof,
        prior,
        tuple((p, pins[r].public_key.hex(), pins[r].authority_ref) for r, p in _ROLE_PURPOSES.items()),
    )
    read = dict(
        read_scope=lambda: _SCOPE,
        read_custody=lambda: snapshot,
        read_custody_origin=lambda: _SCOPE.source,
        qualify_custody_origin=lambda origin, current: origin == current.source,
        read_owner_authorities=lambda: (root, excluded),
        read_native_pin=pins.get,
        read_provider_source=lambda _: None,
        read_policy_generation=lambda: None,
        clock=lambda: _NOW + timedelta(seconds=1),
    )
    intent = package.prepare_installation_intent(
        scope=_SCOPE,
        issued_at=_NOW,
        expires_at=_END,
        deployment_root=root,
        excluded_keys=excluded,
        **read,
    )
    return intent, dict(read, read_approval=lambda: data['intent'])


def prepare():
    keys = {
        p: rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key() for p in _ROLE_PURPOSES.values()
    }
    plan = plan_technical_witness_enrollment(project=_SCOPE.project, cluster_id=_SCOPE.cluster, keys=keys)
    common = dict(
        project=_SCOPE.project,
        cluster=_SCOPE.cluster,
        source=_SCOPE.source,
        image=_SCOPE.image,
        plan_fingerprint=plan.fingerprint,
    )
    raw = recovery.canonical(
        dict(
            schema='kaori.technical_witness.local_provision.v1',
            **common,
            issued_at=_NOW.isoformat(),
            expires_at=_END.isoformat(),
            **{
                p + '_public_key': k.public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                ).decode()
                for p, k in keys.items()
            },
        )
    )
    proof = recovery.canonical(
        dict(
            schema=recovery.readback_schema(technical=True),
            **common,
            intake_sha256=sha256(raw).hexdigest(),
            pins={p: Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex() for p in keys},
        )
    )
    signer = Ed25519PrivateKey.generate()
    data = dict(
        intake=raw.hex(),
        proof=proof.hex(),
        root=signer.public_key().public_bytes_raw().hex(),
        excluded=[Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex() for _ in range(4)],
    )
    intent, read = ports(data)
    data['intent'] = intent.fingerprint
    issued = package.compose_installation_package(
        intent, **read, sign_installation=signer.sign, sign_registry=signer.sign
    )
    wire = package.public_package_wire(issued)
    data.update(wire=wire.hex(), fingerprint=sha256(wire).hexdigest())
    print(canonical_statement(data).decode('ascii'))


def check(role, volume):
    if re.fullmatch(r'kaori-package-fixture-[0-9a-f]{12}', volume) is None:
        raise RuntimeError('Disposable volume required')
    delivery.VOLUME = volume
    data = json.loads(Path('/fixture/public.json').read_bytes())
    intent, read = ports(data)
    assert intent.fingerprint == data['intent']
    args = dict(intent=intent, expected_fingerprint=data['fingerprint'], **read)
    wire = bytes.fromhex(data['wire'])
    if role == 'write':
        assert delivery.install_public_package(wire, **args) == 'published'
        assert delivery.install_public_package(wire, **args) == 'already-recorded'
        print('NATIVE_INSTALLATION_PACKAGE_WRITER=PASS; create-only, exact reuse, public bytes only')
    elif role == 'read':
        result = delivery.read_public_package(**args)
        assert len(result.installation.pins) == 6 and len(result.registry.unavailable) == 4
        assert dict(result.topology.roles)['passive-worker'] == ()
        try:
            delivery.install_public_package(wire, **args)
        except AutomationPilotDenied:
            pass
        else:
            raise RuntimeError('Reader acquired writer authority')
        print('NATIVE_INSTALLATION_PACKAGE_READER=PASS; exact read-only mount, no registered sources or worker access')
    elif role == 'refuse':
        try:
            delivery.read_public_package(**args)
        except AutomationPilotDenied:
            print('NATIVE_INSTALLATION_PACKAGE_MOUNT_REFUSAL=PASS')
        else:
            raise RuntimeError('Unqualified package mount accepted')
    else:
        raise RuntimeError('Unknown fixture operation')


if __name__ == '__main__':
    if sys.argv[1:] == ['prepare']:
        prepare()
    elif len(sys.argv) == 3:
        check(*sys.argv[1:])
    else:
        raise SystemExit('Fixture operation refused')
