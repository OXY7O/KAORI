"""Exact non-authorizing managed console renewal request and native observation tests."""

import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.managed_console_renewal import (
    build_renewal_request,
    qualify_renewal_request,
    target_binding_ref,
)
from app.infrastructure_automation.ssh_trust_authority import ConsoleTarget, qualify_console_artifact
from scripts.devcontainer.managed_console_observation import (
    prepare_managed_console_evidence,
    qualify_native_console_registration,
)


@pytest.fixture
def fixture():
    now = datetime.now(UTC)
    root = Ed25519PrivateKey.generate()
    provider = Ed25519PrivateKey.generate()
    issuer = Ed25519PrivateKey.generate()
    host = Ed25519PrivateKey.generate()
    public = host.public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode('ascii')
    digest = 'sha256:' + sha256(base64.b64decode(public.split()[1])).hexdigest()
    target = ConsoleTarget(
        2, 3, '00000000-0000-4000-8000-000000000001', 'a' * 64, 'b' * 64, '192.0.2.3', 22, digest, 3, 10, 11
    )
    prior = 'sha256:' + 'c' * 64
    record = build_renewal_request(
        target, revoked_revision=2, prior_evidence_ref=prior, now=now - timedelta(seconds=2), nonce='d' * 64
    )
    intent = qualify_renewal_request(record, target, revoked_revision=2, prior_evidence_ref=prior, now=now)
    assert intent is not None
    reg = dict(
        schema='kaori.automation.native_console_registration.v1',
        binding_ref=target_binding_ref(target),
        native_asset_ref='e' * 64,
        provider_source_ref='f' * 64,
        provider_public_key=provider.public_key().public_bytes_raw().hex(),
        issued_at=(now - timedelta(minutes=1)).isoformat(),
        expires_at=(now + timedelta(hours=2)).isoformat(),
    )

    def sign(payload, signer):
        return canonical_statement(dict(payload=payload, signature=signer.sign(canonical_statement(payload)).hex()))

    pin = root.public_key().public_bytes_raw().hex().encode()
    issuer_pin = issuer.public_key().public_bytes_raw().hex().encode()
    reg_wire = sign(reg, root)
    registration = qualify_native_console_registration(
        intent, reg_wire, console_pin=pin, issuer_pin=issuer_pin, now=now
    )
    assert registration is not None
    observed = dict(
        schema='kaori.automation.native_console_observation.v1',
        intent_ref=intent.fingerprint,
        registration_ref=registration.fingerprint,
        native_asset_ref=reg['native_asset_ref'],
        provider_source_ref=reg['provider_source_ref'],
        public_key=public,
        observed_at=(now - timedelta(seconds=1)).isoformat(),
        expires_at=(now + timedelta(minutes=2)).isoformat(),
    )
    return locals()


def test_renewal_request_exact_and_short_lived(fixture):
    f = fixture
    record = f['record']
    assert record['execution_authorized'] is record['trust_authorized'] is False
    assert 'address' not in record and 'public_key' not in record
    assert qualify_renewal_request(record, f['target'], revoked_revision=2, prior_evidence_ref=f['prior'], now=f['now'])
    assert (
        qualify_renewal_request(
            record, replace(f['target'], ssh_port=2222), revoked_revision=2, prior_evidence_ref=f['prior'], now=f['now']
        )
        is None
    )
    assert (
        qualify_renewal_request(record, f['target'], revoked_revision=3, prior_evidence_ref=f['prior'], now=f['now'])
        is None
    )
    assert (
        qualify_renewal_request(
            record, f['target'], revoked_revision=2, prior_evidence_ref=f['prior'], now=f['now'] + timedelta(minutes=10)
        )
        is None
    )


@pytest.mark.parametrize(
    'fault', ['foreign-binding', 'expired', 'issuer-pin', 'host-pin', 'wrong-signature', 'same-root']
)
def test_registration_refuses_foreign_or_nondependent_source(fixture, fault):
    f = fixture
    reg = dict(f['reg'])
    root = f['root']
    if fault == 'foreign-binding':
        reg['binding_ref'] = '0' * 64
    if fault == 'expired':
        reg['expires_at'] = (f['now'] - timedelta(seconds=1)).isoformat()
    if fault == 'issuer-pin':
        reg['provider_public_key'] = f['issuer_pin'].decode()
    if fault == 'host-pin':
        reg['provider_public_key'] = f['host'].public_key().public_bytes_raw().hex()
    if fault == 'same-root':
        reg['provider_public_key'] = f['pin'].decode()
    if fault == 'wrong-signature':
        root = f['provider']
    assert (
        qualify_native_console_registration(
            f['intent'], f['sign'](reg, root), console_pin=f['pin'], issuer_pin=f['issuer_pin'], now=f['now']
        )
        is None
    )


@pytest.mark.parametrize(
    'fault',
    [
        'valid',
        'wrong-intent',
        'wrong-registration',
        'wrong-asset',
        'wrong-source',
        'stale',
        'wrong-signature',
        'changed-key',
        'request-drift',
        'registration-drift',
    ],
)
def test_managed_observation_only_signs_fresh_exact_provider_receipt(fixture, fault):
    f = fixture
    obs = dict(f['observed'])
    if fault == 'wrong-intent':
        obs['intent_ref'] = '0' * 64
    if fault == 'wrong-registration':
        obs['registration_ref'] = '0' * 64
    if fault == 'wrong-asset':
        obs['native_asset_ref'] = '0' * 64
    if fault == 'wrong-source':
        obs['provider_source_ref'] = '0' * 64
    if fault == 'stale':
        obs['observed_at'] = (f['now'] - timedelta(minutes=1)).isoformat()
    if fault == 'changed-key':
        obs['public_key'] = f['root'].public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode('ascii')
    signed = f['sign'](obs, f['root'] if fault == 'wrong-signature' else f['provider'])
    signatures = []
    calls = {'intent': 0, 'registration': 0}

    def intent():
        calls['intent'] += 1
        return f['intent'] if fault != 'request-drift' or calls['intent'] == 1 else None

    def registration():
        calls['registration'] += 1
        return f['reg_wire'] if fault != 'registration-drift' or calls['registration'] == 1 else b'{}'

    def sign(raw):
        signatures.append(raw)
        return f['root'].sign(raw)

    result = prepare_managed_console_evidence(
        expected=f['intent'],
        read_intent=intent,
        read_registration=registration,
        provider_receipt=signed,
        console_pin=f['pin'],
        issuer_pin=f['issuer_pin'],
        clock=lambda: f['now'],
        sign_console=sign,
    )
    if fault == 'valid':
        assert result is not None and len(signatures) == 1
        proof = qualify_console_artifact(f['target'], f['pin'], result, now=f['now'])
        assert proof is not None and proof.public_key == f['public']
        assert proof.expires_at - proof.verified_at == timedelta(hours=1)
    else:
        assert result is None and signatures == []


@pytest.mark.parametrize(
    'fault',
    [
        'success',
        'provider-refused',
        'wrong-proof',
        'publication-mismatch',
        'registration-drift',
        'registration-replaced',
    ],
)
def test_console_controller_claims_once_before_provider_and_never_replays(fixture, tmp_path, fault):
    from scripts.devcontainer.managed_console_renewal_controller import process_managed_console_renewal

    f = fixture
    tmp_path.chmod(0o700)
    calls = []
    published = []
    reads = 0
    replacement = dict(f['reg'], native_asset_ref='1' * 64)
    replacement_wire = f['sign'](replacement, f['root'])
    replacement_reg = qualify_native_console_registration(
        f['intent'], replacement_wire, console_pin=f['pin'], issuer_pin=f['issuer_pin'], now=f['now']
    )

    def registration():
        nonlocal reads
        reads += 1
        if fault == 'registration-replaced' and 'observe' in calls:
            return replacement_wire
        return f['reg_wire'] if fault != 'registration-drift' or reads == 1 else b'{}'

    def observe(intent, registered):
        calls.append('observe')
        assert intent == f['intent'] and registered == f['registration']
        if fault == 'provider-refused':
            raise ValueError('synthetic unavailable')
        obs = dict(f['observed'])
        if fault == 'wrong-proof':
            obs['intent_ref'] = '0' * 64
        if fault == 'registration-replaced':
            obs.update(registration_ref=replacement_reg.fingerprint, native_asset_ref=replacement_reg.native_asset_ref)
        return f['sign'](obs, f['provider'])

    def sign(raw):
        calls.append('sign')
        return f['root'].sign(raw)

    def publish(target, raw):
        calls.append('publish')
        assert target == f['target']
        published.append(raw)

    def read_public(target):
        assert target == f['target']
        if published and fault == 'publication-mismatch':
            return b'{}'
        return published[0] if published else None

    kwargs = dict(
        expected=f['intent'],
        read_intent=lambda: f['intent'],
        read_registration=registration,
        observe_provider=observe,
        console_pin=f['pin'],
        issuer_pin=f['issuer_pin'],
        clock=lambda: f['now'],
        sign_console=sign,
        publish_console=publish,
        read_public=read_public,
        ledger_directory=tmp_path,
    )
    outcome = process_managed_console_renewal(**kwargs)
    if fault == 'success':
        assert outcome == 'recorded' and calls == ['observe', 'sign', 'publish']
        assert qualify_console_artifact(f['target'], f['pin'], published[0], now=f['now']) is not None
    elif fault == 'registration-drift':
        assert outcome == 'held' and calls == []
    elif fault in ('provider-refused', 'wrong-proof', 'registration-replaced'):
        assert outcome == 'held' and calls == ['observe']
    else:
        assert outcome == 'held' and calls == ['observe', 'sign', 'publish']
    previous = list(calls)
    assert process_managed_console_renewal(**kwargs) == 'held'
    assert calls == previous


@pytest.mark.parametrize('fault', ['valid', 'foreign-asset', 'foreign-source', 'wrong-key', 'stale', 'source-drift'])
def test_native_provider_issues_only_current_independent_readback(fixture, fault):
    from scripts.devcontainer.managed_console_provider import NativeConsoleReadback, produce_native_console_receipt

    f = fixture
    reg = f['registration']
    now = f['now']
    calls = []
    seen = []

    def read_registry():
        seen.append(True)
        if fault == 'source-drift' and len(seen) > 1:
            return None
        return reg

    def observe(asset_ref, *, deadline):
        calls.append('observe')
        assert asset_ref == reg.native_asset_ref
        assert deadline == f['intent'].expires_at
        return NativeConsoleReadback(
            native_asset_ref='0' * 64 if fault == 'foreign-asset' else reg.native_asset_ref,
            provider_source_ref='0' * 64 if fault == 'foreign-source' else reg.provider_source_ref,
            public_key=f['root'].public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode('ascii')
            if fault == 'wrong-key'
            else f['public'],
            observed_at=now - timedelta(minutes=1) if fault == 'stale' else now - timedelta(seconds=1),
        )

    def sign(raw):
        calls.append('sign')
        return f['provider'].sign(raw)

    result = produce_native_console_receipt(
        expected=f['intent'],
        registration=reg,
        read_intent=lambda: f['intent'],
        read_registration=read_registry,
        read_native_public_key=observe,
        clock=lambda: now,
        sign_provider=sign,
    )
    if fault == 'valid':
        assert result is not None and calls == ['observe', 'sign']
        published = prepare_managed_console_evidence(
            expected=f['intent'],
            read_intent=lambda: f['intent'],
            read_registration=lambda: f['reg_wire'],
            provider_receipt=result,
            console_pin=f['pin'],
            issuer_pin=f['issuer_pin'],
            clock=lambda: now,
            sign_console=f['root'].sign,
        )
        assert published is not None
    else:
        assert result is None and calls == ['observe']


def test_workstation_adapter_receipt_to_create_only_console_publication(fixture, tmp_path):
    from contextlib import contextmanager

    from scripts.devcontainer.managed_console_provider import produce_native_console_receipt
    from scripts.devcontainer.managed_console_renewal_controller import process_managed_console_renewal
    from scripts.devcontainer.managed_console_workstation import (
        WorkstationAsset,
        read_workstation_public_key,
        workstation_asset_ref,
        workstation_source_ref,
    )

    f = fixture
    vmx = tmp_path / 'fixture.vmx'
    vmx.write_bytes(b'synthetic asset')
    sdk = tmp_path / 'vix.dll'
    sdk.write_bytes(b'synthetic library')
    asset = WorkstationAsset(vmx, sha256(vmx.read_bytes()).hexdigest(), sdk, sha256(sdk.read_bytes()).hexdigest())
    reg = dict(
        f['reg'], native_asset_ref=workstation_asset_ref(asset), provider_source_ref=workstation_source_ref(asset)
    )
    wire = f['sign'](reg, f['root'])
    registered = qualify_native_console_registration(
        f['intent'], wire, console_pin=f['pin'], issuer_pin=f['issuer_pin'], now=f['now']
    )
    ledger = tmp_path / 'ledger'
    ledger.mkdir(mode=0o700)
    observed = []
    published = []

    @contextmanager
    def identity(ref):
        assert ref == registered.native_asset_ref
        secret = bytearray(b'fixture-only')
        yield b'fixture-user', secret
        assert secret == bytearray(len(secret))

    class SDK:
        def __init__(self, path, expected):
            assert path == sdk and expected == asset.sdk_sha256

        def observe_public_key(self, path, *, user, secret, current, scratch):
            assert path == vmx and current()
            observed.append(True)
            return f['public'].encode() + b' fixture@synthetic\n'

    def observe(intent, registration):
        return produce_native_console_receipt(
            expected=intent,
            registration=registration,
            read_intent=lambda: f['intent'],
            read_registration=lambda: registered,
            read_native_public_key=lambda ref, deadline: read_workstation_public_key(
                asset=asset,
                native_asset_ref=ref,
                provider_source_ref=registered.provider_source_ref,
                deadline=deadline,
                clock=lambda: f['now'],
                read_identity=identity,
                scratch=tmp_path,
                sdk_factory=SDK,
            ),
            clock=lambda: f['now'],
            sign_provider=f['provider'].sign,
        )

    def publish(target, raw):
        assert target == f['target']
        published.append(raw)

    inputs = dict(
        expected=f['intent'],
        read_intent=lambda: f['intent'],
        read_registration=lambda: wire,
        observe_provider=observe,
        console_pin=f['pin'],
        issuer_pin=f['issuer_pin'],
        clock=lambda: f['now'],
        sign_console=f['root'].sign,
        publish_console=publish,
        read_public=lambda target: published[0] if published else None,
        ledger_directory=ledger,
    )
    assert process_managed_console_renewal(**inputs) == 'recorded'
    assert process_managed_console_renewal(**inputs) == 'held'
    assert observed == [True] and len(published) == 1
    proof = qualify_console_artifact(f['target'], f['pin'], published[0], now=f['now'])
    assert proof.public_key == f['public']


def test_managed_native_installation_dispatch_requires_exact_activation_and_once_claim(fixture, tmp_path):
    from contextlib import contextmanager

    from scripts.devcontainer.managed_console_native_install import (
        install_native_console,
        native_dispatch,
        native_installation_activation,
        process_native_dispatch,
        qualify_native_dispatch,
        read_native_installation,
    )
    from scripts.devcontainer.managed_console_workstation import (
        WorkstationAsset,
        workstation_asset_ref,
        workstation_source_ref,
    )
    from scripts.devcontainer.managed_console_workstation_service import installed_workstation_observer

    f = fixture
    vmx = tmp_path / 'fixture.vmx'
    vmx.write_bytes(b'synthetic asset')
    dll = tmp_path / 'vix.dll'
    dll.write_bytes(b'synthetic SDK')
    asset = WorkstationAsset(vmx, sha256(vmx.read_bytes()).hexdigest(), dll, sha256(dll.read_bytes()).hexdigest())
    reg_wire = f['sign'](
        dict(
            f['reg'], native_asset_ref=workstation_asset_ref(asset), provider_source_ref=workstation_source_ref(asset)
        ),
        f['root'],
    )
    registration = qualify_native_console_registration(
        f['intent'], reg_wire, console_pin=f['pin'], issuer_pin=f['issuer_pin'], now=f['now']
    )
    controller = Ed25519PrivateKey.generate()
    now = f['now']
    project = 'kaori-dev-fixture'
    source = 'a' * 40
    entry = dict(
        binding_ref=registration.binding_ref,
        native_asset_ref=registration.native_asset_ref,
        provider_source_ref=registration.provider_source_ref,
        credential_ref='1' * 64,
    )
    permit = dict(
        schema='kaori.automation.native_console_install.v1',
        purpose='independent-public-host-key-read',
        project=project,
        source_sha=source,
        connection_id=f['target'].connection_id,
        provider_pin=f['provider'].public_key().public_bytes_raw().hex(),
        controller_pin=controller.public_key().public_bytes_raw().hex(),
        runtime_ref='2' * 64,
        entries=[entry],
        issued_at=(now - timedelta(seconds=10)).isoformat(),
        expires_at=(now + timedelta(days=1)).isoformat(),
        trust_authorized=False,
        execution_authorized=False,
    )
    wire = f['sign'](permit, f['root'])
    activation = f['sign'](native_installation_activation(wire, permit, now=now), f['root'])
    folder = tmp_path / 'install'
    folder.mkdir(mode=0o700)
    scopes = dict(
        project=project,
        source_sha=source,
        connection_id=f['target'].connection_id,
        expected_entries=[entry],
        console_pin=f['pin'],
        issuer_pin=f['issuer_pin'],
        now=now,
        read_runtime_ref=lambda: '2' * 64,
    )
    assert read_native_installation(folder, **scopes) is None
    installation = install_native_console(folder, wire, activation, **scopes)
    assert installation is not None
    assert read_native_installation(folder, **scopes) == installation
    assert install_native_console(folder, wire, activation, **scopes) == installation
    assert read_native_installation(folder, **(scopes | {'read_runtime_ref': lambda: '3' * 64})) is None
    assert read_native_installation(folder, **(scopes | {'source_sha': 'b' * 40})) is None
    from scripts.devcontainer.managed_console_native_install import issue_native_registration

    reissued = issue_native_registration(
        f['intent'],
        installation,
        read_installation=lambda: read_native_installation(folder, **scopes),
        read_intent=lambda: f['intent'],
        console_pin=f['pin'],
        issuer_pin=f['issuer_pin'],
        clock=lambda: now,
        sign_console=f['root'].sign,
    )
    assert reissued is not None
    reg_wire = reissued
    registration = qualify_native_console_registration(
        f['intent'],
        reg_wire,
        console_pin=f['pin'],
        issuer_pin=f['issuer_pin'],
        now=now,
    )
    assert registration is not None
    assert registration.native_asset_ref == entry['native_asset_ref']
    assert registration.expires_at <= now + timedelta(hours=24)
    assert (
        issue_native_registration(
            f['intent'],
            installation,
            read_installation=lambda: None,
            read_intent=lambda: f['intent'],
            console_pin=f['pin'],
            issuer_pin=f['issuer_pin'],
            clock=lambda: now,
            sign_console=f['root'].sign,
        )
        is None
    )
    request = native_dispatch(f['intent'], registration, installation, now=now, sign_controller=controller.sign)
    qualified = qualify_native_dispatch(request, f['intent'], registration, installation, now=now)
    assert qualified is not None
    assert (
        qualify_native_dispatch(request, f['intent'], registration, installation, now=now + timedelta(seconds=91))
        is None
    )
    assert (
        qualify_native_dispatch(
            request.replace(b'kaori-dev-fixture', b'kaori-dev-foreign'),
            f['intent'],
            registration,
            installation,
            now=now,
        )
        is None
    )
    ledger = tmp_path / 'provider'
    ledger.mkdir(mode=0o700)
    calls = []

    @contextmanager
    def lease(credential_ref):
        assert credential_ref == entry['credential_ref']
        secret = bytearray(b'synthetic-only')
        yield b'fixture-user', secret
        assert secret == bytearray(len(secret))

    class SDK:
        def __init__(self, path, expected):
            assert path == dll and expected == asset.sdk_sha256

        def observe_public_key(self, path, *, user, secret, current, scratch):
            assert path == vmx and current()
            calls.append('native-read')
            return f['public'].encode() + b' fixture@synthetic\n'

    observe = installed_workstation_observer(
        installation=installation,
        read_installation=lambda: read_native_installation(folder, **scopes),
        read_asset=lambda ref: asset if ref == entry['native_asset_ref'] else None,
        read_lease=lease,
        clock=lambda: now,
        scratch=tmp_path,
        sdk_factory=SDK,
    )
    kwargs = dict(
        expected=f['intent'],
        registration=registration,
        installation=installation,
        read_installation=lambda: read_native_installation(folder, **scopes),
        read_dispatch=lambda: request,
        read_intent=lambda: f['intent'],
        read_registration=lambda: registration,
        clock=lambda: now,
        observe=observe,
        sign_provider=f['provider'].sign,
        ledger_directory=ledger,
    )
    receipt = process_native_dispatch(request, **kwargs)
    assert receipt is not None and calls == ['native-read']
    assert process_native_dispatch(request, **kwargs) is None
    assert calls == ['native-read']
    proof = prepare_managed_console_evidence(
        expected=f['intent'],
        read_intent=lambda: f['intent'],
        read_registration=lambda: reg_wire,
        provider_receipt=receipt,
        console_pin=f['pin'],
        issuer_pin=f['issuer_pin'],
        clock=lambda: now,
        sign_console=f['root'].sign,
    )
    assert qualify_console_artifact(f['target'], f['pin'], proof, now=now).public_key == f['public']


@pytest.mark.parametrize(
    'fault',
    [
        'wrong-controller',
        'provider-is-issuer',
        'duplicate-asset',
        'wrong-entry',
        'bad-activation',
        'runtime-drift',
        'expired',
    ],
)
def test_installation_fails_closed_before_any_state_write(fixture, tmp_path, fault):
    from scripts.devcontainer.managed_console_native_install import (
        install_native_console,
        native_installation_activation,
    )

    f = fixture
    now = f['now']
    controller = Ed25519PrivateKey.generate()
    entry = dict(
        binding_ref=f['registration'].binding_ref,
        native_asset_ref=f['registration'].native_asset_ref,
        provider_source_ref=f['registration'].provider_source_ref,
        credential_ref='1' * 64,
    )
    permit = dict(
        schema='kaori.automation.native_console_install.v1',
        purpose='independent-public-host-key-read',
        project='kaori-dev-fixture',
        source_sha='a' * 40,
        connection_id=f['target'].connection_id,
        provider_pin=f['provider'].public_key().public_bytes_raw().hex(),
        controller_pin=controller.public_key().public_bytes_raw().hex(),
        runtime_ref='2' * 64,
        entries=[entry],
        issued_at=(now - timedelta(seconds=10)).isoformat(),
        expires_at=(now + timedelta(days=1)).isoformat(),
        trust_authorized=False,
        execution_authorized=False,
    )
    if fault == 'wrong-controller':
        permit['controller_pin'] = permit['provider_pin']
    if fault == 'provider-is-issuer':
        permit['provider_pin'] = f['issuer_pin'].decode()
    if fault == 'duplicate-asset':
        permit['entries'] = [entry, dict(entry, binding_ref='3' * 64)]
    if fault == 'wrong-entry':
        permit['entries'] = [dict(entry, credential_ref='4' * 64)]
    if fault == 'expired':
        permit['expires_at'] = (now - timedelta(seconds=1)).isoformat()
    wire = f['sign'](permit, f['root'])
    activation = f['sign'](
        native_installation_activation(wire, permit, now=now), f['provider'] if fault == 'bad-activation' else f['root']
    )
    tmp_path.chmod(0o700)
    result = install_native_console(
        tmp_path,
        wire,
        activation,
        project='kaori-dev-fixture',
        source_sha='a' * 40,
        connection_id=f['target'].connection_id,
        expected_entries=[entry],
        console_pin=f['pin'],
        issuer_pin=f['issuer_pin'],
        now=now,
        read_runtime_ref=lambda: '3' * 64 if fault == 'runtime-drift' else '2' * 64,
    )
    assert result is None
    assert not list(tmp_path.iterdir())
