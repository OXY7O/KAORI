"""Exact protected registration ties stock controller to real signed host catalog."""

from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest
from test_combined_native_source_host_signer_4800 import host as host
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture

from scripts.devcontainer import managed_native_owner_registration as registration
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical


@pytest.fixture
def selected(host):
    signer, _, owner, old_ports, directory, _, _ = host
    scope = old_ports['read_scope']()
    pin = owner.public_key().public_bytes_raw()
    now = old_ports['clock']()
    purpose = 'independent_clock_reference'
    ref = registration.provider_reference(scope, purpose)
    rows = {p: {'state': 'unavailable'} for p in registration.PURPOSES}
    source_key = sha256(b'fixture provider metadata').hexdigest()
    rows[purpose] = dict(state='registered', public_key=source_key, authority_ref=ref, source_fingerprint='d' * 64)
    ports = dict(
        read_scope=lambda: scope,
        read_owner_key=lambda: pin,
        read_sources=lambda: rows,
        read_active_fingerprint=lambda: None,
        clock=lambda: now,
        issued_at=now,
        expires_at=now + timedelta(minutes=20),
    )
    review = signer.prepare_initial_source_catalog_review(**ports)
    wire = signer.issue_initial_source_catalog(review, **ports, read_approval=lambda: review.fingerprint)
    service = SimpleNamespace(
        directory=directory,
        pin=pin,
        runtime=lambda: None,
        permit=SimpleNamespace(
            project=scope['project'],
            source_sha=scope['source'],
            cluster_id=scope['cluster'],
            workspace_image=scope['image'],
            job_image=scope['image'],
            connection_id=scope['connection_id'],
            source_owner_id=17,
            checker_id=18,
            evidence_ref='a' * 64,
            expires_at=now + timedelta(days=1),
        ),
    )
    payload = dict(
        schema=registration.SCHEMA,
        scope=scope,
        permit_evidence_ref=service.permit.evidence_ref,
        catalog_fingerprint=sha256(wire).hexdigest(),
        predecessor_fingerprint=None,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=15)).isoformat(),
        readers={
            p: (
                {'state': 'registered', 'workload_public_sha256': 'e' * 64}
                if p == purpose
                else {'state': 'unavailable'}
            )
            for p in rows
        },
        policy_generation=None,
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    return service, payload, wire, lambda: now


def test_signed_registration_requires_authorization_and_exact_catalog(selected, monkeypatch):
    service, payload, wire, clock = selected
    monkeypatch.setattr(registration, 'qualify_readers', lambda *a, **kw: None)
    assert registration.read_registered_native_owner(service, now=clock()) is None
    with pytest.raises(ValueError):
        registration.install_native_owner_registration(service, payload, read_approval=lambda: None, clock=clock)
    assert registration.read_registered_native_owner(service, now=clock()) is None
    expected = sha256(canonical(payload)).hexdigest()
    current = registration.install_native_owner_registration(
        service, payload, read_approval=lambda: expected, clock=clock
    )
    assert current.request['catalog_wire'] == wire.hex()
    assert current.payload == payload
    assert registration.read_registered_native_owner(service, now=clock()) == current
    # Preserve one immutable registration, no automatic replacement.
    with pytest.raises(ValueError):
        registration.install_native_owner_registration(
            service,
            dict(payload, policy_generation='f' * 64),
            read_approval=lambda: sha256(canonical(dict(payload, policy_generation='f' * 64))).hexdigest(),
            clock=clock,
        )


def test_registered_reader_and_catalog_state_must_match(selected, monkeypatch):
    service, payload, wire, clock = selected
    monkeypatch.setattr(
        registration, 'qualify_readers', lambda *a, **kw: pytest.fail('invalid selection must not read native')
    )
    bad = dict(
        payload,
        readers=dict(payload['readers'], dns_resolution=dict(state='registered', workload_public_sha256='a' * 64)),
    )
    with pytest.raises(ValueError):
        registration.install_native_owner_registration(
            service, bad, read_approval=lambda: sha256(canonical(bad)).hexdigest(), clock=clock
        )


def test_separate_exact_controller_activation(selected, monkeypatch):
    from scripts.devcontainer.managed_issuer_host_service import native_source_service_unit

    service, payload, wire, clock = selected
    monkeypatch.setattr(registration, 'qualify_readers', lambda *a, **kw: None)
    monkeypatch.setattr(registration, 'qualify_source_package_readiness', lambda *a, **kw: None)
    registration.install_native_owner_registration(
        service, payload, read_approval=lambda: sha256(canonical(payload)).hexdigest(), clock=clock
    )
    content = native_source_service_unit('/home/fixture/KAORI', '/usr/bin/python3')
    assert '--native-source-loop' in content
    calls = []
    assert not registration.native_owner_controller_active(service, content)
    with pytest.raises(ValueError):
        registration.activate_registered_controller(
            service,
            content,
            read_approval=lambda: None,
            start=lambda: calls.append('start'),
            active=lambda: bool(calls),
            clock=clock,
        )
    assert calls == []
    approval = sha256(registration.controller_activation_statement(service, content)).hexdigest()
    registration.activate_registered_controller(
        service,
        content,
        read_approval=lambda: approval,
        start=lambda: calls.append('start'),
        active=lambda: bool(calls),
        clock=clock,
    )
    assert registration.native_owner_controller_active(service, content)
    assert not registration.native_owner_controller_active(service, content + '\n')
    registration.activate_registered_controller(
        service,
        content,
        read_approval=lambda: approval,
        start=lambda: calls.append('start'),
        active=lambda: bool(calls),
        clock=clock,
    )
    assert calls == ['start']


def test_unregistered_controller_does_nothing(selected):
    service, payload, wire, clock = selected
    assert registration.run_registered_native_owner_cycle(service, clock=clock) == 'disabled'


@pytest.mark.parametrize(('outcome', 'exit_code'), [('approval_required', 0), ('dns_policy_required', 1)])
def test_native_service_once_uses_separate_controller(monkeypatch, capsys, outcome, exit_code):
    from scripts.devcontainer import managed_issuer_host_service as service

    fake = SimpleNamespace(directory=None, permit=None, cycle=lambda: pytest.fail('issuer service called'))
    monkeypatch.setattr(service, 'HostService', lambda: fake)
    monkeypatch.setattr(service, 'controller_activation_ready', lambda *a: True)
    monkeypatch.setattr(registration, 'native_owner_controller_active', lambda *a: True)
    monkeypatch.setattr(registration, 'run_registered_native_owner_cycle', lambda *a, **kw: outcome)
    monkeypatch.setattr(service.sys, 'argv', ['fixture', '--native-source-once'])
    assert service.main() == exit_code
    assert 'MANAGED_NATIVE_SOURCE_OWNER=' + outcome.upper() in capsys.readouterr().out


def test_registration_rotates_only_exact_signed_successor(selected, host, monkeypatch):
    import json

    service, payload, wire, clock = selected
    signer, _, owner, _, directory, _, _ = host
    monkeypatch.setattr(registration, 'qualify_readers', lambda *a, **kw: None)
    current = registration.install_native_owner_registration(
        service, payload, read_approval=lambda: sha256(canonical(payload)).hexdigest(), clock=clock
    )
    assert registration.run_registered_native_owner_cycle(service, clock=clock) == 'disabled'
    now = clock() + timedelta(minutes=1)
    previous = json.loads(wire)['payload']
    successor = dict(previous, issued_at=now.isoformat(), expires_at=(now + timedelta(minutes=30)).isoformat())
    renewal_approval = sha256(
        canonical(
            dict(
                schema=signer.JOB_SCHEMA,
                operation='renew_exact_existing_sources',
                scope=payload['scope'],
                owner_public_key=service.pin.hex(),
                sources=previous['sources'],
                maximum_lifetime_seconds=86400,
                execution_authorized=False,
                mutation_authorized=False,
            )
        )
    ).hexdigest()
    statement = canonical(successor)
    signature = signer.sign_catalog_renewal(
        statement,
        read_scope=lambda: payload['scope'],
        read_owner_key=lambda: service.pin,
        read_catalog=lambda: wire,
        read_active_fingerprint=lambda: payload['catalog_fingerprint'],
        read_renewal_approval=lambda: renewal_approval,
        clock=lambda: now,
        expires_at=now + timedelta(minutes=30),
    )
    new_wire = canonical(dict(payload=successor, signature=signature.hex()))
    exact = dict(
        payload,
        catalog_fingerprint=sha256(new_wire).hexdigest(),
        predecessor_fingerprint=payload['catalog_fingerprint'],
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=18)).isoformat(),
    )
    changed = dict(
        exact,
        readers=dict(
            exact['readers'], independent_clock_reference=dict(state='registered', workload_public_sha256='f' * 64)
        ),
    )
    with pytest.raises(ValueError):
        registration.install_native_owner_registration(
            service, changed, read_approval=lambda: sha256(canonical(changed)).hexdigest(), clock=lambda: now
        )
    latest = registration.install_native_owner_registration(
        service, exact, read_approval=lambda: sha256(canonical(exact)).hexdigest(), clock=lambda: now
    )
    assert latest.request['predecessor_wire'] == wire.hex()
    assert latest.request['catalog_wire'] == new_wire.hex()
    assert latest.renewal_approval == renewal_approval
    assert registration.read_registered_native_owner(service, now=now) == latest
    assert (directory / (registration.PREFIX + payload['catalog_fingerprint'] + '.json')).read_bytes() == current.wire

    from scripts.devcontainer import combined_native_setup_owner_transport as transport

    calls = []

    class Reader:
        def __init__(self, host, selected, clock, **kwargs):
            assert selected == latest

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def current(self):
            pass

        def read_pin(self, role):
            assert role.startswith('provider:')
            return None

    def invoke(request, *, ports, clock):
        assert request['predecessor_wire'] == wire.hex() and request['catalog_wire'] == new_wire.hex()
        assert ports.read_renewal_approval() == renewal_approval
        assert ports.read_catalog_approval() == latest.request['catalog_fingerprint']
        calls.append(request['phase'])
        return dict(
            state='renewal_prepared' if request['phase'] == 'prepare-renewal' else 'renewal_recorded',
            registered_count=1,
            unavailable_count=3,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )

    monkeypatch.setattr(registration, 'NativeProviderMetadataReaders', Reader)
    monkeypatch.setattr(transport, 'invoke_native_setup_operator', invoke)
    with pytest.raises(ValueError):
        registration.prepare_registered_source_renewal(service, read_approval=lambda: None, clock=lambda: now)
    assert not calls
    adoption = registration.source_renewal_adoption_approval(latest)
    assert (
        registration.prepare_registered_source_renewal(service, read_approval=lambda: adoption, clock=lambda: now)[
            'state'
        ]
        == 'renewal_prepared'
    )
    assert (
        registration.read_registered_source_renewal(service, latest, clock=lambda: now)['state'] == 'renewal_recorded'
    )
    assert calls == ['prepare-renewal', 'read-renewal']

    # Already active controller must not consume the owner review claim when
    # the exact local adoption journal is absent or refused.
    from scripts.devcontainer import managed_native_owner_host_review as host_review
    from scripts.devcontainer import managed_native_owner_review_journal as review_journal

    monkeypatch.setattr(registration, 'native_owner_controller_active', lambda *args: True)
    monkeypatch.setattr(review_journal, 'read_owner_preparation', lambda *a, **kw: ('not_prepared', None))
    advanced = []
    monkeypatch.setattr(host_review, 'advance_managed_owner_review', lambda *a, **kw: advanced.append(True))

    def refuse(*args, **kwargs):
        raise ValueError('No qualified successor journal')

    monkeypatch.setattr(registration, 'read_registered_source_renewal', refuse)
    with pytest.raises(ValueError):
        registration.run_registered_native_owner_cycle(service, clock=lambda: now, unit_content='fixture')
    assert not advanced


def test_uncertain_controller_start_never_retries(selected, monkeypatch):
    from scripts.devcontainer.managed_issuer_host_service import native_source_service_unit

    service, payload, _, clock = selected
    monkeypatch.setattr(registration, 'qualify_readers', lambda *a, **kw: None)
    monkeypatch.setattr(registration, 'qualify_source_package_readiness', lambda *a, **kw: None)
    registration.install_native_owner_registration(
        service, payload, read_approval=lambda: sha256(canonical(payload)).hexdigest(), clock=clock
    )
    content = native_source_service_unit('/home/fixture/KAORI', '/usr/bin/python3')
    approval = sha256(registration.controller_activation_statement(service, content)).hexdigest()
    calls = []

    def start():
        calls.append(True)
        raise ValueError('Interrupted')

    for _ in range(2):
        with pytest.raises((OSError, ValueError)):
            registration.activate_registered_controller(
                service, content, read_approval=lambda: approval, start=start, active=lambda: False, clock=clock
            )
    assert calls == [True]
    assert not registration.native_owner_controller_active(service, content)


def test_registered_source_generation_requires_explicit_selection_and_native_pin(selected, monkeypatch):
    from scripts.devcontainer import combined_native_setup_owner_transport as transport
    from scripts.devcontainer.combined_native_setup_host_mounts import source_generation_leaves

    service, payload, wire, clock = selected
    monkeypatch.setattr(registration, 'qualify_readers', lambda *a, **kw: None)
    value = registration.install_native_owner_registration(
        service, payload, read_approval=lambda: sha256(canonical(payload)).hexdigest(), clock=clock
    )
    calls = []

    class Reader:
        def __init__(self, host, selected, clock):
            self.selected = selected

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def current(self):
            pass

        def read_pin(self, role):
            source = self.selected.catalog['sources'][role[9:]]
            calls.append(role)
            return None if source['state'] == 'unavailable' else {k: source[k] for k in ('public_key', 'authority_ref')}

    def invoke(request, *, ports, clock, prepare_generation):
        assert prepare_generation is True and request == value.request
        assert ports.read_catalog_approval() == payload['catalog_fingerprint']
        calls.append('generation')
        return dict(
            state='generation_directories_prepared',
            catalog_fingerprint=payload['catalog_fingerprint'],
            leaf_count=len(source_generation_leaves(request)),
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )

    monkeypatch.setattr(registration, 'NativeProviderMetadataReaders', Reader)
    monkeypatch.setattr(transport, 'invoke_native_setup_operator', invoke)
    with pytest.raises(ValueError):
        registration.prepare_registered_source_generation(service, read_approval=lambda: None, clock=clock)
    assert not calls
    approval = registration.source_generation_approval(value)
    assert (
        registration.prepare_registered_source_generation(service, read_approval=lambda: approval, clock=clock)[
            'leaf_count'
        ]
        == 6
    )
    assert calls[-1] == 'generation' and 'provider:independent_clock_reference' in calls


def test_source_receipts_not_ready_prevents_controller_start_or_claim(selected, monkeypatch):
    from scripts.devcontainer.managed_issuer_host_service import native_source_service_unit

    service, payload, _, clock = selected
    monkeypatch.setattr(registration, 'qualify_readers', lambda *a, **kw: None)
    registration.install_native_owner_registration(
        service, payload, read_approval=lambda: sha256(canonical(payload)).hexdigest(), clock=clock
    )
    content = native_source_service_unit('/home/fixture/KAORI', '/usr/bin/python3')
    approval = sha256(registration.controller_activation_statement(service, content)).hexdigest()

    def missing(*args, **kwargs):
        raise ValueError('Independent source receipts not ready')

    monkeypatch.setattr(registration, 'qualify_source_package_readiness', missing)
    with pytest.raises(ValueError):
        registration.activate_registered_controller(
            service,
            content,
            read_approval=lambda: approval,
            start=lambda: pytest.fail('source not ready'),
            active=lambda: False,
            clock=clock,
        )
    assert not (service.directory / (registration.SERVICE_ACTIVATION + '.pending')).exists()
    assert not registration.native_owner_controller_active(service, content)


def test_registered_initial_owner_job_requires_approval_and_readback(selected, monkeypatch):
    from scripts.devcontainer import combined_native_setup_owner_transport as transport

    service, payload, _, clock = selected
    monkeypatch.setattr(registration, 'qualify_readers', lambda *a, **kw: None)
    registered = registration.install_native_owner_registration(
        service, payload, read_approval=lambda: sha256(canonical(payload)).hexdigest(), clock=clock
    )
    calls = []

    class Reader:
        def __init__(self, host, selected, clock):
            self.selected = selected

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def current(self):
            pass

        def read_pin(self, role):
            source = self.selected.catalog['sources'][role[9:]]
            return None if source['state'] == 'unavailable' else {k: source[k] for k in ('public_key', 'authority_ref')}

    def invoke(request, *, ports, clock):
        assert ports.read_catalog_approval() == payload['catalog_fingerprint']
        calls.append(request['phase'])
        return dict(
            state='enrollment_prepared' if request['phase'] == 'prepare-enrollment' else 'enrollment_recorded',
            registered_count=1,
            unavailable_count=3,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )

    monkeypatch.setattr(registration, 'NativeProviderMetadataReaders', Reader)
    monkeypatch.setattr(transport, 'invoke_native_setup_operator', invoke)
    with pytest.raises(ValueError):
        registration.prepare_registered_source_enrollment(service, read_approval=lambda: None, clock=clock)
    assert not calls
    approval = registration.source_enrollment_approval(registered)
    result = registration.prepare_registered_source_enrollment(service, read_approval=lambda: approval, clock=clock)
    assert result['state'] == 'enrollment_prepared'
    result = registration.read_registered_source_enrollment(service, registered, clock=clock)
    assert result['state'] == 'enrollment_recorded'
    assert calls == ['prepare-enrollment', 'read-enrollment']


def test_public_receipt_review_is_exact_independent_signed_source(selected):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    service, payload, wire, clock = selected
    scope = payload['scope']
    purpose = 'independent_clock_reference'
    source_key = Ed25519PrivateKey.generate()
    source = dict(
        state='registered',
        source_fingerprint='d' * 64,
        public_key=source_key.public_key().public_bytes_raw().hex(),
        authority_ref=registration.provider_reference(scope, purpose),
    )
    choice = registration.RegisteredNativeOwner(
        payload,
        dict(
            scope=scope,
            catalog_fingerprint=payload['catalog_fingerprint'],
            issued_at=payload['issued_at'],
            expires_at=payload['expires_at'],
        ),
        dict(sources={p: source if p == purpose else {'state': 'unavailable'} for p in registration.PURPOSES}),
        None,
        (),
        wire,
    )
    value = dict(
        schema='kaori.automation.combined_native_provider_source_identity.v2',
        scope=scope,
        purpose=purpose,
        source_fingerprint=source['source_fingerprint'],
        catalog_fingerprint=payload['catalog_fingerprint'],
        public_key=source['public_key'],
        authority_ref=source['authority_ref'],
        issued_at=payload['issued_at'],
        expires_at=payload['expires_at'],
        execution_authorized=False,
        mutation_authorized=False,
    )

    def signed(body):
        return canonical(dict(payload=body, signature=source_key.sign(canonical(body)).hex()))

    valid = signed(value)
    assert len(registration.source_receipt_approval(choice, purpose, valid, now=clock())) == 64
    for fault in (
        dict(value, catalog_fingerprint='f' * 64),
        dict(value, execution_authorized=True),
        dict(value, source_fingerprint='c' * 64),
        dict(value, purpose='dns_resolution'),
    ):
        with pytest.raises(ValueError):
            registration.source_receipt_approval(choice, purpose, signed(fault), now=clock())
    with pytest.raises(ValueError):
        registration.source_receipt_approval(choice, 'dns_resolution', valid, now=clock())
    with pytest.raises(ValueError):
        registration.source_receipt_approval(choice, purpose, valid, now=clock() + timedelta(days=1))


@pytest.mark.parametrize('fault', [None, 'missing-approval', 'missing-receipt', 'uncertain-publication', 'drift'])
def test_source_batch_approval_and_exact_once_phases(selected, monkeypatch, fault):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    host, payload, wire, clock = selected
    purpose = 'independent_clock_reference'
    source_key = Ed25519PrivateKey.generate()
    source = dict(
        state='registered',
        source_fingerprint='d' * 64,
        public_key=source_key.public_key().public_bytes_raw().hex(),
        authority_ref=registration.provider_reference(payload['scope'], purpose),
    )
    choice = registration.RegisteredNativeOwner(
        payload,
        dict(
            scope=payload['scope'],
            catalog_fingerprint=payload['catalog_fingerprint'],
            issued_at=payload['issued_at'],
            expires_at=payload['expires_at'],
            predecessor_fingerprint=None,
        ),
        dict(sources={p: source if p == purpose else {'state': 'unavailable'} for p in registration.PURPOSES}),
        None,
        (),
        wire,
    )
    body = dict(
        schema='kaori.automation.combined_native_provider_source_identity.v2',
        scope=payload['scope'],
        purpose=purpose,
        source_fingerprint=source['source_fingerprint'],
        catalog_fingerprint=payload['catalog_fingerprint'],
        public_key=source['public_key'],
        authority_ref=source['authority_ref'],
        issued_at=payload['issued_at'],
        expires_at=payload['expires_at'],
        execution_authorized=False,
        mutation_authorized=False,
    )
    receipt = canonical(dict(payload=body, signature=source_key.sign(canonical(body)).hex()))
    receipts = {purpose: receipt}
    approval = registration.source_batch_approval(choice, receipts, now=clock())
    state = {'choice': choice, 'approval': approval}
    calls = []
    monkeypatch.setattr(registration, 'read_registered_native_owner', lambda *a, **kw: state['choice'])
    monkeypatch.setattr(registration, '_active', lambda *a: state['choice'])

    def fast_current(host, actual, *, now):
        if actual != state['choice']:
            raise ValueError('selected protected record changed')

    monkeypatch.setattr(registration, 'require_registered_current', fast_current)

    def generation(host, *, read_approval, clock):
        assert read_approval() == registration.source_generation_approval(choice)
        calls.append('generation')
        if fault == 'drift':
            state['approval'] = None
        return {'leaf_count': 6}

    def publish(host, p, value, *, read_approval, clock):
        assert p == purpose and value == receipt
        assert read_approval() == registration.source_receipt_approval(choice, p, value, now=clock())
        calls.append('publish')
        if fault == 'uncertain-publication':
            raise ValueError('lost response')
        return {'state': 'published', 'receipt_fingerprint': sha256(value).hexdigest()}

    def enroll(host, *, read_approval, clock):
        assert read_approval() == registration.source_enrollment_approval(choice)
        calls.append('enrollment')

    result = {'state': 'enrollment_recorded', 'registered_count': 1, 'unavailable_count': 3}

    def readback(host, actual, *, clock):
        assert actual == choice
        calls.append('readback')
        return result

    monkeypatch.setattr(registration, 'prepare_registered_source_generation', generation)
    monkeypatch.setattr(registration, 'publish_registered_source_receipt', publish)
    monkeypatch.setattr(registration, 'prepare_registered_source_enrollment', enroll)
    monkeypatch.setattr(registration, 'read_registered_source_enrollment', readback)
    args = dict(read_approval=lambda: state['approval'], clock=clock)
    if fault == 'missing-approval':
        state['approval'] = None
    if fault == 'missing-receipt':
        receipts = {}
    if fault is not None:
        with pytest.raises(ValueError):
            registration.prepare_registered_source_batch(host, receipts, **args)
        expected = (
            ['generation', 'publish']
            if fault == 'uncertain-publication'
            else ['generation']
            if fault == 'drift'
            else []
        )
        assert calls == expected
        if expected:
            state['approval'] = approval
            with pytest.raises(ValueError):
                registration.prepare_registered_source_batch(host, receipts, **args)
            assert calls == expected
    else:
        assert registration.prepare_registered_source_batch(host, receipts, **args) == result
        assert registration.prepare_registered_source_batch(host, receipts, **args) == result
        assert calls == ['generation', 'publish', 'enrollment', 'readback', 'readback']


@pytest.mark.parametrize('fault', ['approval', 'expiry'])
def test_owner_registration_refuses_drift_after_claim_before_signing(selected, monkeypatch, fault):
    service, payload, _, clock = selected
    monkeypatch.setattr(registration, 'qualify_readers', lambda *a, **kw: None)
    expected = sha256(canonical(payload)).hexdigest()
    state = {'approval': expected, 'now': clock()}
    create = registration.journal._create
    sign_calls = []
    sign = registration.issuer.sign_with_existing_host_key

    def claim(fd, name, raw):
        create(fd, name, raw)
        if name.startswith(registration.PREFIX) and name.endswith('.pending'):
            if fault == 'approval':
                state['approval'] = None
            else:
                state['now'] += timedelta(minutes=15)

    def signer(*args, **kwargs):
        sign_calls.append(True)
        return sign(*args, **kwargs)

    monkeypatch.setattr(registration.journal, '_create', claim)
    monkeypatch.setattr(registration.issuer, 'sign_with_existing_host_key', signer)
    with pytest.raises(ValueError):
        registration.install_native_owner_registration(
            service, payload, read_approval=lambda: state['approval'], clock=lambda: state['now']
        )
    assert sign_calls == []
    prefix = registration.PREFIX + payload['catalog_fingerprint']
    assert (service.directory / (prefix + '.pending')).is_file()
    assert not (service.directory / (prefix + '.json')).exists()
    assert not (service.directory / registration.ACTIVE).exists()


def test_controller_refuses_approval_drift_after_claim_before_start(selected, monkeypatch):
    from scripts.devcontainer.managed_issuer_host_service import native_source_service_unit

    service, payload, _, clock = selected
    monkeypatch.setattr(registration, 'qualify_readers', lambda *a, **kw: None)
    monkeypatch.setattr(registration, 'qualify_source_package_readiness', lambda *a, **kw: None)
    registration.install_native_owner_registration(
        service, payload, read_approval=lambda: sha256(canonical(payload)).hexdigest(), clock=clock
    )
    content = native_source_service_unit('/home/fixture/KAORI', '/usr/bin/python3')
    state = {'approval': sha256(registration.controller_activation_statement(service, content)).hexdigest()}
    create = registration.journal._create
    calls = []

    def claim(fd, name, raw):
        create(fd, name, raw)
        if name == registration.SERVICE_ACTIVATION + '.pending':
            state['approval'] = None

    monkeypatch.setattr(registration.journal, '_create', claim)
    with pytest.raises(ValueError):
        registration.activate_registered_controller(
            service,
            content,
            read_approval=lambda: state['approval'],
            start=lambda: calls.append(True),
            active=lambda: bool(calls),
            clock=clock,
        )
    assert calls == []
    assert not registration.native_owner_controller_active(service, content)


def test_active_dns_source_waits_for_policy_before_one_shot_owner_claim(selected, monkeypatch):
    service, payload, wire, clock = selected
    scope = payload['scope']
    # Exact active selection projection containing a DNS source but no
    # independently adopted policy generation. The registration itself
    # is outside this controller-gate test.
    catalog = {
        'sources': {
            **{p: {'state': 'unavailable'} for p in registration.PURPOSES},
            'dns_resolution': dict(
                state='registered',
                public_key='b' * 64,
                authority_ref=registration.provider_reference(scope, 'dns_resolution'),
                source_fingerprint='d' * 64,
            ),
        }
    }
    value = registration.RegisteredNativeOwner(
        payload, {'scope': scope, 'predecessor_fingerprint': None}, catalog, None, (), wire
    )
    monkeypatch.setattr(registration, 'read_registered_native_owner', lambda *a, **kw: value)
    # Registration persistence is outside this gate-only fixture. The new
    # stock reader's real signed registration and durable adoption are
    # independently exercised in test_native_dns_stock_approval_4800.
    monkeypatch.setattr(registration, 'require_registered_current', lambda *a, **kw: None)
    monkeypatch.setattr(registration, 'native_owner_controller_active', lambda *a, **kw: True)

    def unexpected(*args, **kwargs):
        pytest.fail('missing DNS policy must not reach native reader or one-shot owner claim')

    monkeypatch.setattr(registration, 'NativeProviderMetadataReaders', unexpected)
    assert (
        registration.run_registered_native_owner_cycle(service, clock=clock, unit_content='fixture')
        == 'dns_policy_required'
    )
    with pytest.raises(ValueError, match='DNS policy'):
        registration.qualify_source_package_readiness(service, value, clock=clock)
