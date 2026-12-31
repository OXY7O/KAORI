"""Protected installer preparation with synthetic host and source ports only."""

from dataclasses import replace

import pytest
from test_combined_native_installation_package_4800 import draft
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_source_identity_4800 import source_ports as source_ports
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW

from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.portable_technical_witness_install import TechnicalCustodyPreflight

CHECKOUT = '/home/fixture/KAORI'


@pytest.fixture
def supervisor_ports(source_ports, monkeypatch, tmp_path):
    from scripts.devcontainer import combined_native_setup_supervisor as supervisor

    f, _, _, expectations, _payload, _ports = source_ports
    snapshot = f['ports']['read_custody']()
    state = {
        'readback': TechnicalCustodyPreflight('qualified', snapshot.prior, snapshot),
        'checkout': CHECKOUT,
        'full_reads': 0,
    }
    calls = []

    def preflight(*args):
        state['full_reads'] += 1
        calls.append(args)
        assert args == (
            f['scope'].project,
            f['scope'].cluster,
            f['scope'].source,
            f['scope'].image,
            CHECKOUT,
            tmp_path / f['scope'].project,
        )
        return state['readback']

    monkeypatch.setattr(supervisor, 'PARENT', tmp_path)
    monkeypatch.setattr(supervisor, 'read_technical_custody_preflight', preflight)

    def recheck(*args):
        calls.append(args[:-1])
        assert args[-1] == state['readback']
        return state['readback']

    monkeypatch.setattr(supervisor, 'recheck_qualified_technical_custody', recheck, raising=False)

    ports = supervisor.ProtectedNativeSetupPorts(
        read_scope=f['ports']['read_scope'],
        read_checkout=lambda: state['checkout'],
        qualify_custody_origin=f['ports']['qualify_custody_origin'],
        read_owner_authorities=f['ports']['read_owner_authorities'],
        read_native_pin=f['ports']['read_native_pin'],
        read_source_expectation=expectations.get,
        read_policy_generation=f['ports']['read_policy_generation'],
        clock=f['ports']['clock'],
    )
    return f, supervisor, ports, state, calls


def prepare(f, supervisor, ports):
    return supervisor.prepare_native_setup_from_host(
        scope=f['scope'],
        issued_at=_NOW,
        expires_at=_END,
        ports=ports,
    )


def test_supervisor_returns_existing_exact_intent_only(supervisor_ports):
    f, supervisor, ports, state, calls = supervisor_ports
    result = prepare(f, supervisor, ports)
    assert result.state == 'sources_required'
    assert result.intent == draft(f)
    assert set(result.unavailable) == PURPOSES - {'dns_resolution'}
    assert len(calls) >= 2 and state['full_reads'] == 1
    assert result.execution_authorized is result.mutation_authorized is False
    assert f['signed'] == []


def test_supervisor_absent_custody_does_not_read_owner_provider_or_policy(supervisor_ports):
    f, supervisor, ports, state, calls = supervisor_ports
    state['readback'] = replace(state['readback'], state='custody_required', completed=None)

    def prohibited(*args):
        pytest.fail('Custody absent; owner/source/pin/policy must not be read')

    ports = replace(
        ports,
        read_owner_authorities=prohibited,
        read_native_pin=prohibited,
        read_source_expectation=prohibited,
        read_policy_generation=prohibited,
    )
    result = prepare(f, supervisor, ports)
    assert result.state == 'custody_required'
    assert result.intent is None and set(result.unavailable) == PURPOSES
    assert len(calls) >= 2
    assert f['signed'] == []


@pytest.mark.parametrize(
    'fault',
    [
        'foreign-scope',
        'checkout-drift',
        'unsafe-checkout',
        'partial',
        'owner-drift',
        'invalid-owner',
        'native-pin-drift',
        'source-failure',
        'custody-drift',
        'expired',
    ],
)
def test_supervisor_refuses_without_signing(supervisor_ports, fault):
    f, supervisor, ports, state, calls = supervisor_ports
    if fault == 'foreign-scope':
        f['current_scope'] = replace(f['scope'], connection_id=999)
    elif fault == 'checkout-drift':
        readings = iter([CHECKOUT, '/foreign/KAORI'])
        ports = replace(ports, read_checkout=lambda: next(readings))
    elif fault == 'unsafe-checkout':
        state['checkout'] = '/home/fixture/../KAORI'
    elif fault == 'partial':
        state['readback'] = replace(state['readback'], completed=None)
    elif fault == 'owner-drift':
        real = ports.read_owner_authorities()
        readings = iter([real, (b'0' * 32, real[1])])
        ports = replace(ports, read_owner_authorities=lambda: next(readings))
    elif fault == 'invalid-owner':
        ports = replace(ports, read_owner_authorities=lambda: (b'bad', ()))
    elif fault == 'native-pin-drift':
        f['native']['provider:dns_resolution'] = f['native']['appointment']
    elif fault == 'source-failure':
        ports = replace(ports, read_source_expectation=lambda p: None)
    elif fault == 'custody-drift':
        current = supervisor.recheck_qualified_technical_custody

        def changed(*args):
            result = current(*args)
            if len(calls) > 1:
                return replace(result, state='custody_required', completed=None)
            return result

        # The fixture's captured source never changes; the protected readback must refuse.
        supervisor.recheck_qualified_technical_custody = changed
    elif fault == 'expired':
        f['now'] = _END
    with pytest.raises(AutomationPilotDenied):
        prepare(f, supervisor, ports)
    assert f['signed'] == []


def test_supervisor_does_not_accept_generic_mapping_or_caller_selected_provider_port(supervisor_ports):
    f, supervisor, ports, _, _ = supervisor_ports
    with pytest.raises(AutomationPilotDenied):
        prepare(f, supervisor, {'read_scope': ports.read_scope})
    assert 'read_provider_source' not in supervisor.ProtectedNativeSetupPorts.__dataclass_fields__
    assert 'read_preflight' not in supervisor.ProtectedNativeSetupPorts.__dataclass_fields__
    assert f['signed'] == []


def review(f, supervisor, ports):
    return supervisor.prepare_native_setup_review(
        scope=f['scope'],
        issued_at=_NOW,
        expires_at=_END,
        ports=ports,
    )


def test_review_handoff_redacts_exact_intent_and_distinguishes_qualification_from_installation(supervisor_ports):
    from app.common.credential_version_proof import canonical_statement

    f, supervisor, ports, _, _ = supervisor_ports
    result = review(f, supervisor, ports)
    assert result.preparation.intent == draft(f)
    assert result.approval_fingerprint == result.preparation.intent.fingerprint
    display = result.presentation()
    assert display['state'] == 'sources_required'
    assert display['qualified_custody_count'] == 6
    assert display['qualified_source_count'] == 1
    assert len(display['remaining']) == 3
    assert display['installation_recorded'] is False
    assert (
        display['execution_authorized'] is display['mutation_authorized'] is display['full_preflight_verified'] is False
    )
    raw = canonical_statement(display)
    assert b'fingerprint' not in raw and b'public_key' not in raw
    assert f['scope'].project.encode() not in raw and f['scope'].source.encode() not in raw
    assert result.approval_fingerprint.encode() not in raw
    assert f['signed'] == []


def test_review_missing_custody_has_unknown_source_count_and_no_approval(supervisor_ports):
    f, supervisor, ports, state, _ = supervisor_ports
    state['readback'] = replace(state['readback'], state='custody_required', completed=None)
    result = review(f, supervisor, ports)
    assert result.approval_fingerprint is None
    display = result.presentation()
    assert display['state'] == 'custody_required'
    assert display['qualified_custody_count'] == 0
    assert display['qualified_source_count'] is None
    assert display['remaining'] == ()
    assert not display['installation_recorded']
    assert f['signed'] == []


def test_review_unqualified_is_not_a_false_missing_custody_or_source(supervisor_ports):
    f, supervisor, ports, state, _ = supervisor_ports
    state['readback'] = replace(state['readback'], completed=None)
    result = review(f, supervisor, ports)
    assert result.approval_fingerprint is None
    display = result.presentation()
    assert display['state'] == 'unqualified'
    assert display['qualified_custody_count'] is display['qualified_source_count'] is None
    assert not display['installation_recorded']
    assert f['signed'] == []


def test_review_all_sources_ready_still_needs_owner_approval(supervisor_ports, source_ports):
    from dataclasses import asdict

    from test_combined_native_installation_package_4800 import register
    from test_remote_technical_signed_handoff_4800 import _envelope

    f, supervisor, ports, _, _ = supervisor_ports
    _, reader, dirs, expected, payload, _ = source_ports
    for purpose in PURPOSES - {'dns_resolution'}:
        register(f, purpose)
        source = f['provider_sources'][purpose]
        expected[purpose] = reader.NativeProviderExpectation(
            f['scope'], purpose, 'registered', source, payload['catalog_fingerprint']
        )
        body = dict(
            payload,
            scope=asdict(f['scope']),
            purpose=purpose,
            source_fingerprint=source.source_fingerprint,
            public_key=source.pin.public_key.hex(),
            authority_ref=source.pin.authority_ref,
        )
        wire = _envelope(body, f['keys']['provider:' + purpose])
        (dirs[purpose] / reader.FILE).write_bytes(wire)
        (dirs[purpose] / reader.COMMIT).write_bytes(reader._commit_bytes(wire))
    result = review(f, supervisor, ports)
    display = result.presentation()
    assert display['state'] == 'approval_required'
    assert display['qualified_source_count'] == 4
    assert display['remaining'] == ()
    assert result.approval_fingerprint == result.preparation.intent.fingerprint
    assert display['installation_recorded'] is False
    assert display['execution_authorized'] is False
    assert f['signed'] == []


@pytest.mark.parametrize('fault', ['none', 'wrong', 'scope', 'source', 'expired', 'approval-drift', 'forged-review'])
def test_exact_owner_handoff_requalifies_before_any_signer(supervisor_ports, fault):
    f, supervisor, ports, _, _ = supervisor_ports
    result = review(f, supervisor, ports)
    approval = result.approval_fingerprint
    if fault == 'none':
        approval = None
    elif fault == 'wrong':
        approval = 'f' * 64
    elif fault == 'scope':
        f['current_scope'] = replace(f['scope'], connection_id=321)
    elif fault == 'source':
        f['native'].pop('provider:dns_resolution')
    elif fault == 'expired':
        f['now'] = _END
    elif fault == 'forged-review':
        result = replace(result, preparation=replace(result.preparation, unavailable=()))
    readings = iter([approval, None]) if fault == 'approval-drift' else None
    with pytest.raises(AutomationPilotDenied):
        supervisor.qualify_native_setup_review_approval(
            review=result,
            ports=ports,
            read_approval=lambda: next(readings) if readings else approval,
        )
    assert f['signed'] == []


def test_partial_installation_intent_can_be_reviewed_but_never_claims_full_preflight(supervisor_ports):
    f, supervisor, ports, _, _ = supervisor_ports
    result = review(f, supervisor, ports)
    approved = supervisor.qualify_native_setup_review_approval(
        review=result,
        ports=ports,
        read_approval=lambda: result.approval_fingerprint,
    )
    assert approved == result.preparation.intent
    assert len(approved.sources) == 1
    assert result.presentation()['full_preflight_verified'] is False
    assert result.presentation()['installation_recorded'] is False
    assert f['signed'] == []


def compose_review(f, supervisor, ports, result):
    return supervisor.compose_reviewed_native_setup(
        review=result,
        ports=ports,
        read_approval=f['ports']['read_approval'],
        sign_installation=f['ports']['sign_installation'],
        sign_registry=f['ports']['sign_registry'],
    )


def test_reviewed_package_uses_canonical_bound_ports_and_independent_readback(supervisor_ports):
    from hashlib import sha256

    from scripts.devcontainer import combined_native_installation_package as package

    f, supervisor, ports, _, _ = supervisor_ports
    result = review(f, supervisor, ports)
    f['approved'] = result.approval_fingerprint
    composed = compose_review(f, supervisor, ports, result)
    assert composed.intent == result.preparation.intent
    assert f['signed'] == ['installation', 'registry']
    assert len(composed.registry.registrations) == 1
    assert set(composed.registry.unavailable) == PURPOSES - {'dns_resolution'}
    assert dict(composed.topology.roles)['passive-worker'] == ()
    wire = package.public_package_wire(composed)
    read = supervisor.qualify_reviewed_native_setup_package(
        wire,
        expected_fingerprint=sha256(wire).hexdigest(),
        review=result,
        ports=ports,
        read_approval=f['ports']['read_approval'],
    )
    assert read == composed
    assert f['signed'] == ['installation', 'registry']
    assert result.presentation()['installation_recorded'] is False
    assert result.presentation()['full_preflight_verified'] is False


@pytest.mark.parametrize(
    'fault',
    [
        'missing-approval',
        'wrong-approval',
        'scope',
        'source',
        'custody',
        'expiry',
        'source-after-signature',
        'approval-after-signature',
        'invalid-signature',
    ],
)
def test_reviewed_package_refuses_before_next_signature(supervisor_ports, fault):
    f, supervisor, ports, state, _ = supervisor_ports
    result = review(f, supervisor, ports)
    f['approved'] = result.approval_fingerprint
    if fault == 'missing-approval':
        f['approved'] = None
    elif fault == 'wrong-approval':
        f['approved'] = '0' * 64
    elif fault == 'scope':
        f['current_scope'] = replace(f['scope'], connection_id=1000)
    elif fault == 'source':
        f['native'].pop('provider:dns_resolution')
    elif fault == 'custody':
        state['readback'] = replace(state['readback'], state='custody_required', completed=None)
    elif fault == 'expiry':
        f['now'] = _END
    else:
        original = f['ports']['sign_installation']

        def changed(statement):
            signature = original(statement)
            if fault == 'source-after-signature':
                f['native'].pop('provider:dns_resolution')
            elif fault == 'approval-after-signature':
                f['approved'] = None
            else:
                signature = b'x' * 64
            return signature

        f['ports']['sign_installation'] = changed

    with pytest.raises(AutomationPilotDenied):
        compose_review(f, supervisor, ports, result)
    assert f['signed'] == (
        ['installation'] if fault in ('source-after-signature', 'approval-after-signature', 'invalid-signature') else []
    )


@pytest.mark.parametrize('fault', ['wire', 'digest', 'approval', 'source'])
def test_reviewed_package_readback_never_signs_again(supervisor_ports, fault):
    from hashlib import sha256

    from scripts.devcontainer import combined_native_installation_package as package

    f, supervisor, ports, _, _ = supervisor_ports
    result = review(f, supervisor, ports)
    f['approved'] = result.approval_fingerprint
    composed = compose_review(f, supervisor, ports, result)
    wire = package.public_package_wire(composed)
    fingerprint = sha256(wire).hexdigest()
    if fault == 'wire':
        wire += b' '
    elif fault == 'digest':
        fingerprint = '0' * 64
    elif fault == 'approval':
        f['approved'] = None
    elif fault == 'source':
        f['native'].pop('provider:dns_resolution')
    with pytest.raises(AutomationPilotDenied):
        supervisor.qualify_reviewed_native_setup_package(
            wire,
            expected_fingerprint=fingerprint,
            review=result,
            ports=ports,
            read_approval=f['ports']['read_approval'],
        )
    assert f['signed'] == ['installation', 'registry']


def test_reviewed_complete_sources_compose_but_do_not_install(supervisor_ports, source_ports):
    from dataclasses import asdict

    from test_combined_native_installation_package_4800 import register
    from test_remote_technical_signed_handoff_4800 import _envelope

    f, supervisor, ports, _, _ = supervisor_ports
    _, reader, dirs, expected, payload, _ = source_ports
    for purpose in PURPOSES - {'dns_resolution'}:
        register(f, purpose)
        source = f['provider_sources'][purpose]
        expected[purpose] = reader.NativeProviderExpectation(
            f['scope'], purpose, 'registered', source, payload['catalog_fingerprint']
        )
        body = dict(
            payload,
            scope=asdict(f['scope']),
            purpose=purpose,
            source_fingerprint=source.source_fingerprint,
            public_key=source.pin.public_key.hex(),
            authority_ref=source.pin.authority_ref,
        )
        wire = _envelope(body, f['keys']['provider:' + purpose])
        (dirs[purpose] / reader.FILE).write_bytes(wire)
        (dirs[purpose] / reader.COMMIT).write_bytes(reader._commit_bytes(wire))
    result = review(f, supervisor, ports)
    f['approved'] = result.approval_fingerprint
    composed = compose_review(f, supervisor, ports, result)
    assert len(composed.registry.registrations) == 4 and not composed.registry.unavailable
    assert f['signed'] == ['installation', 'registry']
    assert dict(composed.topology.roles)['passive-worker'] == ()
    assert result.presentation()['installation_recorded'] is False
    assert result.presentation()['full_preflight_verified'] is False


@pytest.mark.parametrize('fault', [None, 'changed-generation', 'bad-catalog', 'absent-custody'])
def test_installer_binds_approved_catalog_generation_directly_to_existing_setup(supervisor_ports, source_ports, fault):
    from dataclasses import asdict
    from hashlib import sha256

    from test_remote_technical_signed_handoff_4800 import _envelope

    f, supervisor, ports, state, _ = supervisor_ports
    _, reader, dirs, expected, payload, _ = source_ports
    source = expected['dns_resolution'].source
    rows = {p: {'state': 'unavailable'} for p in PURPOSES}
    rows['dns_resolution'] = {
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
    catalog = _envelope(body, f['deployment'])
    digest = sha256(catalog).hexdigest()
    payload['catalog_fingerprint'] = digest
    receipt = _envelope(payload, f['keys']['provider:dns_resolution'])
    path = dirs['dns_resolution']
    (path / reader.FILE).write_bytes(receipt)
    (path / reader.COMMIT).write_bytes(reader._commit_bytes(receipt))
    reads = []

    def prohibited(*args):
        pytest.fail('generic source expectation must not be used by catalog-bound installer')

    def read_catalog():
        if fault == 'absent-custody':
            pytest.fail('absent custody must not read source catalog')
        if fault == 'bad-catalog':
            return b'{}'
        return catalog

    def read_digest():
        reads.append(1)
        return 'f' * 64 if fault == 'changed-generation' and len(reads) > 4 else digest

    if fault == 'absent-custody':
        state['readback'] = replace(state['readback'], state='custody_required', completed=None)

    bound = supervisor.bind_catalog_native_setup_ports(
        scope=f['scope'],
        ports=replace(ports, read_source_expectation=prohibited),
        read_catalog=read_catalog,
        read_catalog_fingerprint=read_digest,
    )
    if fault in ('changed-generation', 'bad-catalog'):
        with pytest.raises(AutomationPilotDenied):
            prepare(f, supervisor, bound)
    else:
        result = prepare(f, supervisor, bound)
        if fault == 'absent-custody':
            assert result.state == 'custody_required' and not reads
        else:
            assert result.state == 'sources_required' and result.intent.sources == (source,)
        assert f['signed'] == []


@pytest.mark.parametrize('all_unavailable', [False, True])
def test_reconstructed_catalog_generation_cannot_reuse_previous_owner_approval(
    supervisor_ports, source_ports, all_unavailable
):
    from dataclasses import asdict
    from datetime import timedelta
    from hashlib import sha256

    from test_remote_technical_signed_handoff_4800 import _envelope

    f, supervisor, ports, _, _ = supervisor_ports
    _, reader, dirs, expected, payload, _ = source_ports
    purpose = 'dns_resolution'
    source = expected[purpose].source
    rows = {p: {'state': 'unavailable'} for p in PURPOSES}
    if all_unavailable:
        (dirs[purpose] / reader.FILE).unlink()
        (dirs[purpose] / reader.COMMIT).unlink()
        f['native'].pop('provider:' + purpose)
        f['provider_sources'].pop(purpose)
        f['dns'] = None
    else:
        rows[purpose] = {
            'state': 'registered',
            'public_key': source.pin.public_key.hex(),
            'authority_ref': source.pin.authority_ref,
            'source_fingerprint': source.source_fingerprint,
        }

    def reconstruct(expires):
        body = {
            'schema': reader.CATALOG_SCHEMA,
            'scope': asdict(f['scope']),
            'sources': rows,
            'issued_at': _NOW.isoformat(),
            'expires_at': expires.isoformat(),
            'execution_authorized': False,
            'mutation_authorized': False,
        }
        catalog = _envelope(body, f['deployment'])
        digest = sha256(catalog).hexdigest()
        if not all_unavailable:
            receipt = _envelope(dict(payload, catalog_fingerprint=digest), f['keys']['provider:' + purpose])
            (dirs[purpose] / reader.FILE).write_bytes(receipt)
            (dirs[purpose] / reader.COMMIT).write_bytes(reader._commit_bytes(receipt))
        return supervisor.bind_catalog_native_setup_ports(
            scope=f['scope'], ports=ports, read_catalog=lambda: catalog, read_catalog_fingerprint=lambda: digest
        ), digest

    first, prior_digest = reconstruct(_END)
    prior = review(f, supervisor, first)
    assert prior.approval_fingerprint is not None
    f['approved'] = prior.approval_fingerprint
    successor, next_digest = reconstruct(_END + timedelta(minutes=15))
    assert next_digest != prior_digest
    current = review(f, supervisor, successor)
    assert current.approval_fingerprint is not None
    assert current.approval_fingerprint != prior.approval_fingerprint
    with pytest.raises(AutomationPilotDenied):
        compose_review(f, supervisor, successor, prior)
    assert f['signed'] == []


def test_reviewed_setup_installer_publishes_only_exact_owner_package(supervisor_ports, monkeypatch, tmp_path):
    import os
    from hashlib import sha256

    from scripts.devcontainer import combined_native_installation_delivery as delivery
    from scripts.devcontainer import combined_native_installation_package as package

    f, supervisor, ports, _, _ = supervisor_ports
    result = review(f, supervisor, ports)
    f['approved'] = result.approval_fingerprint
    composed = compose_review(f, supervisor, ports, result)
    wire = package.public_package_wire(composed)
    store = tmp_path / 'package-writer'
    store.mkdir()
    monkeypatch.setattr(delivery, '_open_directory', lambda *a, **kw: os.open(store, os.O_RDONLY | os.O_DIRECTORY))
    args = dict(
        review=result,
        ports=ports,
        read_approval=f['ports']['read_approval'],
        expected_fingerprint=sha256(wire).hexdigest(),
    )
    assert supervisor.publish_reviewed_native_setup_package(wire, **args) == 'published'
    reader = supervisor.reviewed_native_setup_package_read_ports(**args)
    assert delivery.read_public_package(**reader) == composed
    assert supervisor.publish_reviewed_native_setup_package(wire, **args) == 'already-recorded'
    f['approved'] = None
    with pytest.raises(AutomationPilotDenied):
        supervisor.publish_reviewed_native_setup_package(wire, **args)
    assert f['signed'] == ['installation', 'registry']
    assert (store / 'package.json').read_bytes() == wire
