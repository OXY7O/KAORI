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
CATALOG = 'c' * 64


@pytest.fixture
def source_ports(package_fixture, monkeypatch, tmp_path):
    from scripts.devcontainer import combined_native_source_identity as reader

    f = package_fixture
    scope = f['scope']
    dirs = {purpose: tmp_path / purpose for purpose in PURPOSES}
    for path in dirs.values():
        path.mkdir()

    monkeypatch.setattr(reader, 'IDENTITY_PATHS', dirs)
    monkeypatch.setattr(reader, '_require_mount', lambda actual_scope, purpose, catalog_fingerprint: None)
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
            scope, p, 'registered' if p == P else 'unavailable', source if p == P else None, CATALOG
        )
        for p in PURPOSES
    }
    payload = dict(
        schema=reader.SCHEMA,
        scope=asdict(scope),
        purpose=P,
        source_fingerprint=source.source_fingerprint,
        catalog_fingerprint=CATALOG,
        public_key=source.pin.public_key.hex(),
        authority_ref=source.pin.authority_ref,
        issued_at=_NOW.isoformat(),
        expires_at=_END.isoformat(),
        execution_authorized=False,
        mutation_authorized=False,
    )
    wire = _envelope(payload, f['keys']['provider:' + P])
    (dirs[P] / reader.FILE).write_bytes(wire)
    (dirs[P] / reader.COMMIT).write_bytes(reader._commit_bytes(wire))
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
    mounts = reader.source_identity_mounts(f['scope'], CATALOG)
    assert len(mounts) == 4
    assert all(m.endswith(',readonly') and f['scope'].project in m for m in mounts)
    assert len(set(mounts)) == 4
    writer = reader.source_identity_writer_mount(f['scope'], P, CATALOG)
    assert writer.endswith('target=/run/kaori/combined-native-source-identity-writer')
    assert reader._subpath(f['scope'], P, CATALOG) in writer
    assert reader.source_identity_mounts(replace(f['scope'], source='1' * 40), CATALOG) != mounts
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
        'commit-mismatch',
        'commit-missing',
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
    elif fault == 'commit-mismatch':
        (dirs[P] / reader.COMMIT).write_bytes(b'{}')
        rewrite = False
    elif fault == 'commit-missing':
        (dirs[P] / reader.COMMIT).unlink()
        rewrite = False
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
        wire = _envelope(payload, signer)
        path.write_bytes(wire)
        (dirs[P] / reader.COMMIT).write_bytes(reader._commit_bytes(wire))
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


def test_source_identity_enrollment_writes_only_current_independent_signed_receipt(source_ports, monkeypatch):
    f, reader, dirs, expected, _, ports = source_ports
    wire = (dirs[P] / reader.FILE).read_bytes()
    # A disposable, root-owned writer directory; the fixed mount qualification
    # is exercised independently by the Docker mount fixture.
    (dirs[P] / reader.FILE).unlink()
    (dirs[P] / reader.COMMIT).unlink()
    monkeypatch.setattr(reader, '_WRITER_PATH', dirs[P])
    monkeypatch.setattr(reader, '_require_identity_mount', lambda *a, **kw: None)
    result = reader.publish_native_source_identity(wire, purpose=P, **ports)
    assert result == 'published'
    assert (dirs[P] / reader.FILE).read_bytes() == wire
    assert reader.bind_native_provider_source_reader(**ports)(P) == expected[P].source
    assert reader.publish_native_source_identity(wire, purpose=P, **ports) == 'already-recorded'
    assert f['signed'] == []
    assert len(list(dirs[P].iterdir())) == 2
    # A different signed valid receipt must not replace the existing generation.
    import json
    from datetime import timedelta

    payload = json.loads(wire)['payload']
    payload['expires_at'] = (_END - timedelta(seconds=1)).isoformat()
    other = _envelope(payload, f['keys']['provider:' + P])
    with pytest.raises(AutomationPilotDenied):
        reader.publish_native_source_identity(other, purpose=P, **ports)
    assert (dirs[P] / reader.FILE).read_bytes() == wire


@pytest.mark.parametrize('fault', ['wrong-pin', 'unavailable', 'wrong-signature', 'foreign-scope', 'scope-drift'])
def test_enrollment_refuses_unqualified_receipt_before_writer(source_ports, monkeypatch, fault):
    f, reader, dirs, expectations, payload, ports = source_ports
    path = dirs[P] / reader.FILE
    path.unlink()
    (dirs[P] / reader.COMMIT).unlink()
    signer = f['keys']['provider:' + P]
    if fault == 'wrong-pin':
        f['native']['provider:' + P] = f['pins']['provider:' + next(iter(PURPOSES - {P}))]
    elif fault == 'unavailable':
        expectations[P] = replace(expectations[P], state='unavailable', source=None)
    elif fault == 'wrong-signature':
        signer = f['deployment']
    elif fault == 'foreign-scope':
        payload['scope']['connection_id'] += 1
    elif fault == 'scope-drift':
        f['current_scope'] = replace(f['scope'], connection_id=1000)
    monkeypatch.setattr(reader, '_open_identity_writer', lambda *a: pytest.fail('unqualified receipt reached writer'))
    with pytest.raises(AutomationPilotDenied):
        reader.publish_native_source_identity(_envelope(payload, signer), purpose=P, **ports)
    assert not list(dirs[P].iterdir())
    assert not f['signed']


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'wrong-source',
        'wrong-pin',
        'owner-drift',
        'binding-drift',
        'wrong-signer',
        'scope-after-binding',
        'expiry-after-binding',
    ],
)
def test_issue_source_receipt_from_exact_owner_selected_native_bindings(source_ports, fault):
    from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
    from scripts.devcontainer.combined_linux_provider_port import source_manifest_fingerprint

    f, reader, _, expectations, _, ports = source_ports
    assets = ('fixture-a', 'fixture-b', 'fixture-c')
    bindings = {
        asset: LocalSourceBinding(P, asset, str(i) * 64, '4' * 64, resolver_fingerprint='5' * 64)
        for i, asset in enumerate(assets, 1)
    }
    fingerprint = source_manifest_fingerprint(P, assets, bindings.__getitem__)
    source = replace(expectations[P].source, source_fingerprint=fingerprint)
    expectations[P] = replace(expectations[P], source=source)
    signing = []
    reads = []

    def read_binding(asset):
        reads.append(asset)
        if len(reads) == 2 * len(assets):
            if fault == 'scope-after-binding':
                f['current_scope'] = replace(f['scope'], connection_id=1000)
            elif fault == 'expiry-after-binding':
                f['now'] = _END
        if fault == 'binding-drift' and len(reads) > len(assets):
            return replace(bindings[asset], resolver_fingerprint='6' * 64)
        return bindings[asset]

    def sign(statement):
        signing.append(statement)
        key = f['deployment'] if fault == 'wrong-signer' else f['keys']['provider:' + P]
        return key.sign(statement)

    if fault == 'wrong-source':
        expectations[P] = replace(expectations[P], source=replace(source, source_fingerprint='7' * 64))
    elif fault == 'wrong-pin':
        f['native']['provider:' + P] = f['pins']['provider:' + next(iter(PURPOSES - {P}))]
    elif fault == 'owner-drift':
        values = iter([expectations[P], replace(expectations[P], state='unavailable', source=None)])
        ports['read_expectation'] = lambda purpose: next(values)

    def issue():
        return reader.issue_native_source_identity(
            purpose=P, assets=assets, read_binding=read_binding, sign=sign, issued_at=_NOW, expires_at=_END, **ports
        )

    if fault:
        with pytest.raises(AutomationPilotDenied):
            issue()
        assert len(signing) == (1 if fault == 'wrong-signer' else 0)
    else:
        wire = issue()
        reader._qualify_wire(wire, f['scope'], source, f['now'], CATALOG)
        assert len(signing) == 1
        assert len(reads) >= 2 * len(assets)


@pytest.mark.parametrize(
    'fault', [None, 'missing-purpose', 'self-appointed', 'wrong-digest', 'authority', 'expired', 'owner-drift']
)
def test_owner_source_catalog_is_independently_pinned_and_explicit(source_ports, fault):
    from hashlib import sha256

    f, reader, _, expected, _, ports = source_ports
    owner_key = f['deployment']
    selected = expected[P].source
    sources = {purpose: {'state': 'unavailable'} for purpose in PURPOSES}
    sources[P] = {
        'state': 'registered',
        'public_key': selected.pin.public_key.hex(),
        'authority_ref': selected.pin.authority_ref,
        'source_fingerprint': selected.source_fingerprint,
    }
    payload = {
        'schema': 'kaori.automation.combined_native_source_catalog.v1',
        'scope': asdict(f['scope']),
        'sources': sources,
        'issued_at': _NOW.isoformat(),
        'expires_at': _END.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    if fault == 'missing-purpose':
        sources.pop(next(iter(PURPOSES - {P})))
    elif fault == 'self-appointed':
        owner_key = f['keys']['provider:' + P]
    elif fault == 'authority':
        payload['execution_authorized'] = True
    elif fault == 'expired':
        payload['expires_at'] = _NOW.isoformat()

    wire = _envelope(payload, owner_key)
    digest = sha256(wire).hexdigest() if fault != 'wrong-digest' else 'a' * 64
    owner = f['deployment'].public_key().public_bytes_raw()
    values = iter([owner, b'a' * 32]) if fault == 'owner-drift' else None

    def read_owner():
        return next(values) if values is not None else owner

    def read():
        return reader.bind_native_source_expectation_catalog(
            scope=f['scope'],
            read_scope=ports['read_scope'],
            read_owner_key=read_owner,
            read_catalog=lambda: wire,
            read_expected_fingerprint=lambda: digest,
            clock=ports['clock'],
            excluded_keys=f['excluded'],
        )(P)

    if fault:
        with pytest.raises(AutomationPilotDenied):
            read()
    else:
        assert read() == replace(expected[P], catalog_fingerprint=digest)


def test_failed_post_write_currentness_cannot_be_read_as_committed(source_ports, monkeypatch):
    f, reader, dirs, expectations, _, ports = source_ports
    path = dirs[P] / reader.FILE
    wire = path.read_bytes()
    path.unlink()
    (dirs[P] / reader.COMMIT).unlink()
    original = expectations[P]
    write = reader._write_once_public_receipt

    def interrupted(fd, name, value, verify):
        result = write(fd, name, value, verify)
        expectations[P] = replace(original, state='unavailable', source=None)
        return result

    monkeypatch.setattr(reader, '_WRITER_PATH', dirs[P])
    monkeypatch.setattr(reader, '_require_identity_mount', lambda *a, **kw: None)
    monkeypatch.setattr(reader, '_write_once_public_receipt', interrupted)
    with pytest.raises(AutomationPilotDenied):
        reader.publish_native_source_identity(wire, purpose=P, **ports)
    assert path.read_bytes() == wire  # preserve uncertain evidence
    expectations[P] = original
    with pytest.raises(AutomationPilotDenied):
        reader.bind_native_provider_source_reader(**ports)(P)
    with pytest.raises(AutomationPilotDenied):
        reader.publish_native_source_identity(wire, purpose=P, **ports)
    assert not (dirs[P] / reader.COMMIT).exists()
    assert path.read_bytes() == wire


def test_detached_writer_directory_is_refused_before_publication(source_ports, monkeypatch):
    f, reader, dirs, _, _, ports = source_ports
    path = dirs[P] / reader.FILE
    wire = path.read_bytes()
    path.unlink()
    (dirs[P] / reader.COMMIT).unlink()
    detached = dirs[P].with_name('detached-writer')
    monkeypatch.setattr(reader, '_WRITER_PATH', dirs[P])
    monkeypatch.setattr(reader, '_require_identity_mount', lambda *a, **kw: None)
    lock = reader.fcntl.flock

    def detach(fd, flags):
        lock(fd, flags)
        dirs[P].rename(detached)
        dirs[P].mkdir()

    monkeypatch.setattr(reader.fcntl, 'flock', detach)
    with pytest.raises(AutomationPilotDenied):
        reader.publish_native_source_identity(wire, purpose=P, **ports)
    assert not list(detached.iterdir())
    assert not list(dirs[P].iterdir())


def test_same_scope_new_catalog_has_separate_immutable_mounts_and_refuses_old_receipt(source_ports):
    f, reader, dirs, expected, _, ports = source_ports
    prior = expected[P]
    current = '9' * 64
    assert prior.catalog_fingerprint != current
    assert reader.source_identity_mounts(f['scope'], prior.catalog_fingerprint) != reader.source_identity_mounts(
        f['scope'], current
    )
    assert reader.source_identity_writer_mount(f['scope'], P, prior.catalog_fingerprint) != (
        reader.source_identity_writer_mount(f['scope'], P, current)
    )
    read = reader.bind_native_provider_source_reader(**ports)
    assert read(P) == prior.source
    original = (dirs[P] / reader.FILE).read_bytes()
    expected[P] = replace(prior, catalog_fingerprint=current)
    with pytest.raises(AutomationPilotDenied):
        read(P)
    assert (dirs[P] / reader.FILE).read_bytes() == original


@pytest.mark.parametrize('fault', [None, 'pin-drift', 'source-drift', 'expired', 'owner-drift', 'not-extended'])
def test_renew_catalog_preserves_scope_keys_sources_and_explicit_absence(source_ports, fault):
    from datetime import timedelta
    from hashlib import sha256

    f, reader, dirs, expected, source_payload, ports = source_ports
    owner = f['deployment']
    source = expected[P].source
    rows = {p: {'state': 'unavailable'} for p in PURPOSES}
    rows[P] = {
        'state': 'registered',
        'public_key': source.pin.public_key.hex(),
        'authority_ref': source.pin.authority_ref,
        'source_fingerprint': source.source_fingerprint,
    }
    payload = {
        'schema': reader.CATALOG_SCHEMA,
        'scope': asdict(f['scope']),
        'sources': rows,
        'issued_at': _NOW.isoformat(),
        'expires_at': _END.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    catalog = _envelope(payload, owner)
    digest = sha256(catalog).hexdigest()
    source_payload['catalog_fingerprint'] = digest
    receipt = _envelope(source_payload, f['keys']['provider:' + P])
    (dirs[P] / reader.FILE).write_bytes(receipt)
    (dirs[P] / reader.COMMIT).write_bytes(reader._commit_bytes(receipt))
    actual_owner = owner.public_key().public_bytes_raw()
    owner_pin = [actual_owner]
    calls = []
    if fault == 'pin-drift':
        f['native']['provider:' + P] = f['pins']['provider:' + next(iter(PURPOSES - {P}))]
    elif fault == 'source-drift':
        (dirs[P] / reader.FILE).write_bytes(b'{}')
    elif fault == 'expired':
        f['now'] = _END
    elif fault == 'owner-drift':
        owner_pin[0] = b'a' * 32
    expires = _END if fault == 'not-extended' else _END + timedelta(minutes=30)

    def sign(statement):
        calls.append(statement)
        return owner.sign(statement)

    def renew():
        return reader.renew_native_source_catalog(
            scope=f['scope'],
            read_scope=ports['read_scope'],
            read_owner_key=lambda: owner_pin[0],
            read_catalog=lambda: catalog,
            read_expected_fingerprint=lambda: digest,
            read_native_pin=ports['read_native_pin'],
            clock=ports['clock'],
            expires_at=expires,
            sign_owner=sign,
            excluded_keys=f['excluded'],
        )

    if fault:
        with pytest.raises(AutomationPilotDenied):
            renew()
        assert calls == []
    else:
        next_wire = renew()
        next_digest = sha256(next_wire).hexdigest()
        assert next_digest != digest and len(calls) == 1
        result = reader.bind_native_source_expectation_catalog(
            scope=f['scope'],
            read_scope=ports['read_scope'],
            read_owner_key=lambda: actual_owner,
            read_catalog=lambda: next_wire,
            read_expected_fingerprint=lambda: next_digest,
            clock=ports['clock'],
            excluded_keys=f['excluded'],
        )
        assert result(P).source == source and result(P).catalog_fingerprint == next_digest
        assert all(result(p).source is None for p in PURPOSES - {P})
        assert (dirs[P] / reader.FILE).read_bytes() == receipt


def test_installer_generation_plan_uses_only_signed_owner_selected_writer_mounts(source_ports):
    from hashlib import sha256

    f, reader, _, expected, _, ports = source_ports
    owner = f['deployment']
    source = expected[P].source
    rows = {p: {'state': 'unavailable'} for p in PURPOSES}
    rows[P] = {
        'state': 'registered',
        'public_key': source.pin.public_key.hex(),
        'authority_ref': source.pin.authority_ref,
        'source_fingerprint': source.source_fingerprint,
    }
    body = {
        'schema': reader.CATALOG_SCHEMA,
        'scope': asdict(f['scope']),
        'sources': rows,
        'issued_at': _NOW.isoformat(),
        'expires_at': _END.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    wire = _envelope(body, owner)
    digest = sha256(wire).hexdigest()
    args = dict(
        scope=f['scope'],
        read_scope=ports['read_scope'],
        read_owner_key=lambda: owner.public_key().public_bytes_raw(),
        read_catalog=lambda: wire,
        read_expected_fingerprint=lambda: digest,
        clock=ports['clock'],
        excluded_keys=f['excluded'],
    )
    plan = reader.plan_native_source_generation(**args)
    assert plan.catalog_fingerprint == digest
    assert plan.reader_mounts == reader.source_identity_mounts(f['scope'], digest)
    assert plan.writer_mounts == ((P, reader.source_identity_writer_mount(f['scope'], P, digest)),)
    assert set(plan.unavailable) == PURPOSES - {P}
    assert plan.execution_authorized is plan.mutation_authorized is False
    with pytest.raises(AutomationPilotDenied):
        reader.plan_native_source_generation(**{**args, 'read_expected_fingerprint': lambda: 'a' * 64})


def test_network_source_receipt_binds_distinct_independent_policy_authority(source_ports):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
    from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
    from scripts.devcontainer.combined_linux_provider_port import source_manifest_fingerprint

    f, reader, _, expectations, _, ports = source_ports
    purpose = 'network_path_policy'
    register(f, purpose)
    assets = ('fixture-a', 'fixture-b', 'fixture-c')
    bindings = {
        asset: LocalSourceBinding(purpose, asset, str(i) * 64, '4' * 64, network_namespace_ref=str(i + 4) * 64)
        for i, asset in enumerate(assets, 1)
    }
    authority = NetworkPolicyAuthority(Ed25519PrivateKey.generate().public_key().public_bytes_raw(), 'a' * 64, 'b' * 64)
    selected = replace(
        f['provider_sources'][purpose],
        source_fingerprint=source_manifest_fingerprint(
            purpose, assets, bindings.__getitem__, network_authority=authority
        ),
    )
    expectations[purpose] = reader.NativeProviderExpectation(f['scope'], purpose, 'registered', selected, CATALOG)
    signing = []

    def sign(statement):
        signing.append(statement)
        return f['keys']['provider:' + purpose].sign(statement)

    kwargs = dict(
        purpose=purpose,
        assets=assets,
        read_binding=bindings.__getitem__,
        sign=sign,
        issued_at=_NOW,
        expires_at=_END,
        **ports,
    )
    for other in (
        None,
        replace(authority, source_fingerprint='c' * 64),
        replace(authority, public_key=selected.pin.public_key),
    ):
        with pytest.raises(AutomationPilotDenied):
            reader.issue_native_source_identity(
                **kwargs, read_network_authority=None if other is None else lambda: other
            )
        assert not signing
    wire = reader.issue_native_source_identity(**kwargs, read_network_authority=lambda: authority)
    reader._qualify_wire(wire, f['scope'], selected, f['now'], CATALOG)
    assert len(signing) == 1
