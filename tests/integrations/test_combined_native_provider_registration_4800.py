"""Signed source registration and fixed installer topology, fixture only."""

from dataclasses import asdict
from datetime import timedelta
from hashlib import sha256

import pytest
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_combined_native_witness_producer_4800 import produce
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _envelope

from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_provider_registration as registration
from scripts.devcontainer import combined_native_witness_installer as installer
from scripts.devcontainer import combined_native_witness_producer as producer

P = 'dns_resolution'


def installed(f, registered):
    manifest = {
        **f['manifest'],
        'pins': {
            role: row
            for role, row in f['manifest']['pins'].items()
            if not role.startswith('provider:') or role.split(':', 1)[1] in registered
        },
    }
    wire = _envelope(manifest, f['deployment'])
    actual = {k: v for k, v in f['pins'].items() if k in manifest['pins']}
    value = producer.qualify_native_witness_installation(
        wire,
        expected_fingerprint=sha256(wire).hexdigest(),
        deployment_root=f['deployment'].public_key().public_bytes_raw(),
        scope=f['scope'],
        now=_NOW + timedelta(seconds=1),
        read_native_pin=actual.get,
        excluded_keys=f['excluded'],
    )
    return value, actual


def registry(f, inst, purposes, modify=None, read_source=None, clock=None):
    sources = {
        p: registration.NativeProviderRegistration(
            inst.fingerprint, p, dict(inst.pins)['provider:' + p], sha256(('source:' + p).encode()).hexdigest()
        )
        for p in purposes
    }
    body = {
        'schema': registration.REGISTRY_SCHEMA,
        'purpose': 'combined_native_provider_registration',
        'scope': asdict(inst.scope),
        'installation_fingerprint': inst.fingerprint,
        'sources': {
            p: (
                {
                    'state': 'registered',
                    'public_key': sources[p].pin.public_key.hex(),
                    'provider_authority_ref': sources[p].pin.authority_ref,
                    'source_fingerprint': sources[p].source_fingerprint,
                }
                if p in sources
                else {'state': 'unavailable'}
            )
            for p in sorted(PURPOSES)
        },
        'issued_at': _NOW.isoformat(),
        'expires_at': _END.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    if modify:
        modify(body)
    wire = _envelope(body, f['deployment'])
    return registration.qualify_native_provider_registry(
        wire,
        expected_fingerprint=sha256(wire).hexdigest(),
        installation=inst,
        read_current=lambda: inst,
        clock=clock or (lambda: _NOW + timedelta(seconds=1)),
        read_source_registration=read_source or sources.get,
    )


def test_absent_sources_are_explicit_and_need_no_invented_provider_keys(prepared):
    f = prepared
    inst, actual = installed(f, ())
    assert len(inst.pins) == 6 and not any(role.startswith('provider:') for role in actual)
    reg = registry(f, inst, ())
    assert reg.registrations == () and set(reg.unavailable) == PURPOSES
    assert produce({**f, 'installation': inst}, wires={}) is None
    topo = installer.prepare_native_witness_topology(
        inst, reg, read_installation=lambda: inst, read_registry=lambda: reg, clock=lambda: _NOW + timedelta(seconds=1)
    )
    roles = dict(topo.roles)
    assert roles['passive-worker'] == ()
    assert not any(role.startswith('provider-writer:') for role in roles)
    assert len(roles['provider-reader']) == 4 and all('readonly' in m for m in roles['provider-reader'])
    assert (
        installer.qualify_native_witness_topology(
            topo,
            read_installation=lambda: inst,
            read_registry=lambda: reg,
            clock=lambda: _NOW + timedelta(seconds=1),
            read_role_mounts=lambda: roles,
        )
        == topo
    )


def test_only_registered_provider_gets_writer_and_policy_generation_is_immutable(prepared):
    f = prepared
    inst, _ = installed(f, (P,))
    reg = registry(f, inst, (P,))
    topo = installer.prepare_native_witness_topology(
        inst,
        reg,
        read_installation=lambda: inst,
        read_registry=lambda: reg,
        clock=lambda: _NOW + timedelta(seconds=1),
        policy_generation='b' * 64,
    )
    roles = dict(topo.roles)
    assert set(role for role in roles if role.startswith('provider-writer:')) == {'provider-writer:' + P}
    assert len(roles['provider-writer:' + P]) == 1 and 'readonly' not in roles['provider-writer:' + P][0]
    assert all('readonly' in m for m in roles['coordinator'])
    assert 'b' * 64 in ' '.join(roles['policy-writer'])
    drift = {**roles, 'passive-worker': roles['provider-reader']}
    with pytest.raises(AutomationPilotDenied):
        installer.qualify_native_witness_topology(
            topo,
            read_installation=lambda: inst,
            read_registry=lambda: reg,
            clock=lambda: _NOW + timedelta(seconds=1),
            read_role_mounts=lambda: drift,
        )


@pytest.mark.parametrize(
    'fault',
    [
        'wrong-scope',
        'wrong-installation',
        'source-drift',
        'absent-but-present',
        'missing-status',
        'foreign-pin',
        'mutation',
        'expired',
    ],
)
def test_signed_registration_fails_closed_on_drift(prepared, fault):
    f = prepared
    inst, _ = installed(f, (P,))

    def change(body):
        if fault == 'wrong-scope':
            body['scope']['connection_id'] = 999
        elif fault == 'wrong-installation':
            body['installation_fingerprint'] = '0' * 64
        elif fault == 'missing-status':
            body['sources'].pop('network_path_policy')
        elif fault == 'foreign-pin':
            body['sources'][P]['public_key'] = '0' * 64
        elif fault == 'mutation':
            body['mutation_authorized'] = True
        elif fault == 'expired':
            body['expires_at'] = _NOW.isoformat()

    read = None
    if fault == 'source-drift':

        def read(purpose):
            return (
                registration.NativeProviderRegistration(inst.fingerprint, P, dict(inst.pins)['provider:' + P], 'a' * 64)
                if purpose == P
                else None
            )

    if fault == 'absent-but-present':

        def read(purpose):
            return registration.NativeProviderRegistration(
                inst.fingerprint, P, dict(inst.pins)['provider:' + P], sha256(('source:' + P).encode()).hexdigest()
            )

    with pytest.raises(AutomationPilotDenied):
        registry(f, inst, (P,), change, read)
