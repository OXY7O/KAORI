"""Synthetic DNS policy write/read across actual isolated Docker mounts.

All signing occurs in disposable prepare, only public data is written to the
separate writer/reader processes. No live provider, role or X300 source.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_combined_dns_policy_4800 import fixture_policy
from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS, _envelope

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_dns_policy import read_protected_combined_dns_policy
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_witness_installer as installer
from scripts.devcontainer import combined_native_witness_producer as producer
from tests.integrations.combined_native_installation_delivery_fixture_4800 import _SCOPE


def prepare():
    # Synthetic signing root and six independent native public role pins.
    policy_wire, policy_key, generation = fixture_policy(_context(), _TARGETS, issued=_NOW, expires=_END)
    deployment = Ed25519PrivateKey.generate()
    pins = {
        'appointment': Ed25519PrivateKey.generate().public_key().public_bytes_raw(),
        'dns-policy': policy_key,
        **{'witness:' + p: Ed25519PrivateKey.generate().public_key().public_bytes_raw() for p in PURPOSES},
    }
    body = {
        'schema': producer.INSTALL_SCHEMA,
        'purpose': 'combined_native_witness_installation',
        'scope': asdict(_SCOPE),
        'pins': {
            role: {'public_key': key.hex(), 'authority_ref': sha256(role.encode()).hexdigest()}
            for role, key in pins.items()
        },
        'issued_at': _NOW.isoformat(),
        'expires_at': _END.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    wire = _envelope(body, deployment)
    print(
        canonical_statement(
            dict(
                installation=wire.hex(),
                root=deployment.public_key().public_bytes_raw().hex(),
                policy_root=policy_key.hex(),
                generation=generation,
                policy=policy_wire.hex(),
                pins={
                    role: {'public_key': key.hex(), 'authority_ref': sha256(role.encode()).hexdigest()}
                    for role, key in pins.items()
                },
            )
        ).decode('ascii')
    )


def read_fixture(role, volume):
    if re.fullmatch(r'kaori-policy-fixture-[0-9a-f]{12}', volume) is None:
        raise RuntimeError('Disposable fixture volume required')
    installer.VOLUME = volume
    data = json.loads(Path('/fixture/public.json').read_bytes())
    wire = bytes.fromhex(data['installation'])
    pins = {
        role: producer.NativePublicPin(bytes.fromhex(pin['public_key']), pin['authority_ref'])
        for role, pin in data['pins'].items()
    }
    from datetime import timedelta

    now = _NOW + timedelta(seconds=1)
    installed = producer.qualify_native_witness_installation(
        wire,
        expected_fingerprint=sha256(wire).hexdigest(),
        deployment_root=bytes.fromhex(data['root']),
        scope=_SCOPE,
        now=now,
        read_native_pin=pins.get,
        excluded_keys=(),
    )
    policy = bytes.fromhex(data['policy'])
    generation = data['generation']
    if role == 'write':
        installer.install_native_public_root(
            installed, 'policy', clock=lambda: now, read_current=lambda: installed, policy_generation=generation
        )
        kwargs = dict(
            installation=installed,
            base_context=_context(),
            targets=_TARGETS,
            wire=policy,
            expected_fingerprint=generation,
            scope_expires_at=_END,
            clock=lambda: now,
            read_current=lambda: installed,
            read_provider_policy=lambda: (policy, generation),
        )
        assert installer.publish_native_dns_policy(**kwargs) == 'published'
        assert installer.publish_native_dns_policy(**kwargs) == 'already-recorded'
        print('NATIVE_POLICY_WRITER=PASS; create-only public generation')
        return
    args = dict(
        base_context=_context(),
        targets=_TARGETS,
        scope_expires_at=_END,
        now=now,
        expected_root_public_key=bytes.fromhex(data['policy_root']),
        expected_policy_fingerprint=generation,
    )
    if role == 'read':
        assert read_protected_combined_dns_policy(**args).policy_fingerprint == generation
        for mismatch in (dict(expected_root_public_key=b'x' * 32), dict(expected_policy_fingerprint='0' * 64)):
            try:
                read_protected_combined_dns_policy(**{**args, **mismatch})
            except AutomationPilotDenied:
                pass
            else:
                raise AssertionError('wrong exact root/generation accepted')
        print('NATIVE_POLICY_READER=PASS; nonroot readonly exact generation')
    elif role == 'refuse':
        try:
            read_protected_combined_dns_policy(**args)
        except AutomationPilotDenied:
            print('NATIVE_POLICY_REQUIRED_REFUSAL=PASS')
        else:
            raise AssertionError('unqualified required mount accepted')
    else:
        raise AssertionError('Unknown fixture role')


if __name__ == '__main__':
    if sys.argv[1:] == ['prepare']:
        prepare()
    elif len(sys.argv) == 3:
        read_fixture(sys.argv[1], sys.argv[2])
    else:
        raise SystemExit(1)
