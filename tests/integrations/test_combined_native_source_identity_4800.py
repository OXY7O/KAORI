"""Installer-only independent source identity readback, synthetic providers only."""

from dataclasses import asdict, replace

import pytest
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_installation_package_4800 import prepare_setup, register
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _envelope

from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.portable_technical_witness_install import TechnicalCustodyPreflight

P = 'dns_resolution'


@pytest.fixture
def source_ports(package_fixture, monkeypatch, tmp_path):
    from scripts.devcontainer import combined_native_source_identity as reader

    f = package_fixture
    scope = f['scope']
    dirs = {purpose: tmp_path / purpose for purpose in PURPOSES}
    for path in dirs.values():
        path.mkdir()

    monkeypatch.setattr(reader, 'IDENTITY_PATHS', dirs)
    monkeypatch.setattr(reader, '_require_mount', lambda actual_scope, purpose: None)
    monkeypatch.setattr(
        reader,
        'read_authority_file',
        lambda path, name: (path / name).read_bytes() if (path / name).is_file() else None,
    )
    register(f, P)
    f['dns'] = 'd' * 64
    source = f['provider_sources'][P]
    expected = {
        p: reader.NativeProviderExpectation(
            scope, p, 'registered' if p == P else 'unavailable', source if p == P else None
        )
        for p in PURPOSES
    }
    payload = dict(
        schema=reader.SCHEMA,
        scope=asdict(scope),
        purpose=P,
        source_fingerprint=source.source_fingerprint,
        public_key=source.pin.public_key.hex(),
        authority_ref=source.pin.authority_ref,
        issued_at=_NOW.isoformat(),
        expires_at=_END.isoformat(),
        execution_authorized=False,
        mutation_authorized=False,
    )
    wire = _envelope(payload, f['keys']['provider:' + P])
    (dirs[P] / reader.FILE).write_bytes(wire)
    ports = dict(
        scope=scope,
        read_scope=f['ports']['read_scope'],
        read_expectation=expected.get,
        read_native_pin=f['ports']['read_native_pin'],
        clock=f['ports']['clock'],
        excluded_keys=(
            *f['excluded'],
            f['deployment'].public_key().public_bytes_raw(),
            *(pin.public_key for role, pin in f['native'].items() if not role.startswith('provider:')),
        ),
    )
    return f, reader, dirs, expected, payload, ports


def test_exact_identity_adapter_feeds_canonical_intent_and_no_signing(source_ports):
    f, reader, _, _, _, ports = source_ports
    f['ports']['read_provider_source'] = reader.bind_native_provider_source_reader(**ports)
    snapshot = f['ports']['read_custody']()
    result = prepare_setup(f, lambda: TechnicalCustodyPreflight('qualified', snapshot.prior, snapshot))
    assert result.state == 'sources_required'
    assert result.intent.sources == (f['provider_sources'][P],)
    assert set(result.unavailable) == PURPOSES - {P}
    assert f['signed'] == []


def test_source_mounts_are_separate_read_only_and_scope_bound(source_ports):
    f, reader, dirs, _, _, _ = source_ports
    mounts = reader.source_identity_mounts(f['scope'])
    assert len(mounts) == 4
    assert all(m.endswith(',readonly') and f['scope'].project in m for m in mounts)
    assert len(set(mounts)) == 4
    assert reader.source_identity_mounts(replace(f['scope'], source='1' * 40)) != mounts
    assert all(str(path) in ' '.join(mounts) for path in dirs.values())


@pytest.mark.parametrize(
    'fault',
    [
        'missing',
        'malformed',
        'wrong-purpose',
        'foreign-scope',
        'wrong-key',
        'wrong-reference',
        'wrong-source',
        'wrong-signer',
        'expired',
        'forbidden-authority',
        'extra',
        'unavailable-pin',
        'missing-expectation',
        'unexpected-file',
        'unreadable',
        'scope-drift',
        'owner-drift',
        'reused-root',
    ],
)
def test_identity_refuses_uncertain_or_unqualified_sources(source_ports, monkeypatch, fault):
    f, reader, dirs, expected, payload, ports = source_ports
    path = dirs[P] / reader.FILE
    missing = next(iter(PURPOSES - {P}))
    purpose = P
    signer = f['keys']['provider:' + P]
    rewrite = True
    if fault == 'missing':
        path.unlink()
        rewrite = False
    elif fault == 'malformed':
        path.write_bytes(b'{}')
        rewrite = False
    elif fault == 'wrong-purpose':
        payload['purpose'] = missing
    elif fault == 'foreign-scope':
        payload['scope']['connection_id'] += 1
    elif fault == 'wrong-key':
        payload['public_key'] = '1' * 64
    elif fault == 'wrong-reference':
        payload['authority_ref'] = '2' * 64
    elif fault == 'wrong-source':
        payload['source_fingerprint'] = '3' * 64
    elif fault == 'wrong-signer':
        signer = f['deployment']
    elif fault == 'expired':
        payload['expires_at'] = _NOW.isoformat()
    elif fault == 'forbidden-authority':
        payload['execution_authorized'] = True
    elif fault == 'extra':
        (dirs[P] / 'other').write_text('extra')
    elif fault == 'unavailable-pin':
        purpose = missing
        f['native']['provider:' + missing] = f['pins']['provider:' + missing]
    elif fault == 'missing-expectation':
        purpose = missing
        expected.pop(missing)
    elif fault == 'unexpected-file':
        purpose = missing
        (dirs[missing] / reader.FILE).write_bytes(path.read_bytes())
    elif fault == 'unreadable':
        monkeypatch.setattr(reader, 'read_authority_file', lambda *a: None)
    elif fault == 'scope-drift':
        f['current_scope'] = replace(f['scope'], connection_id=1000)
    elif fault == 'owner-drift':
        original = expected[P]
        readings = iter([original, replace(original, state='unavailable', source=None)])
        ports['read_expectation'] = lambda p: next(readings)
    elif fault == 'reused-root':
        ports['excluded_keys'] += (f['provider_sources'][P].pin.public_key,)
    if rewrite:
        path.write_bytes(_envelope(payload, signer))
    with pytest.raises(AutomationPilotDenied):
        reader.bind_native_provider_source_reader(**ports)(purpose)
    assert f['signed'] == []


def test_unavailable_is_explicit_owner_readback_on_empty_mount(source_ports):
    f, reader, dirs, expected, _, ports = source_ports
    read = reader.bind_native_provider_source_reader(**ports)
    missing = next(iter(PURPOSES - {P}))
    assert read(missing) is None
    assert list(dirs[missing].iterdir()) == []
    del expected[missing]
    with pytest.raises(AutomationPilotDenied):
        read(missing)
    assert f['signed'] == []
