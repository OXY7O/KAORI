"""Launch phase consumes only a typed, public and independently qualified owner session."""

import os
from dataclasses import asdict
from hashlib import sha256

import pytest
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal

from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def phase_session(renewal, monkeypatch, tmp_path):
    from scripts.devcontainer import combined_native_installation_delivery as delivery
    from scripts.devcontainer import combined_native_installation_package as package
    from scripts.devcontainer import combined_native_setup_job as native
    from scripts.devcontainer import combined_native_setup_launch as launch
    from scripts.devcontainer.portable_technical_witness_install import TechnicalCustodyPreflight

    _, ports, _, f, _, _, _, _ = renewal
    read = ports['package_read_ports']
    intent = read['intent']
    # Already qualified exact package for fixture publication, signed by
    # independent fixture owner; the native phase cannot sign.
    value = package.compose_installation_package(
        intent,
        **{k: v for k, v in read.items() if k not in ('intent', 'expected_fingerprint')},
        sign_installation=f['ports']['sign_installation'],
        sign_registry=f['ports']['sign_registry'],
    )
    wire = package.public_package_wire(value)
    snapshot = read['read_custody']()
    calls = []
    state = {
        'approval': intent.fingerprint,
        'catalog': intent.source_catalog_fingerprint,
        'package': sha256(wire).hexdigest(),
    }

    def rpc(op, argument=None):
        calls.append(op)
        if op == 'scope':
            return asdict(intent.scope)
        if op == 'custody':
            return launch.public_custody_readback(TechnicalCustodyPreflight('qualified', snapshot.prior, snapshot))
        if op == 'owner':
            root, excluded = read['read_owner_authorities']()
            return [root.hex(), [k.hex() for k in excluded]]
        if op == 'pin':
            pin = read['read_native_pin'](argument)
            return None if pin is None else {'public_key': pin.public_key.hex(), 'authority_ref': pin.authority_ref}
        if op == 'origin':
            return argument == snapshot.origin
        if op == 'policy':
            return read['read_policy_generation']()
        if op == 'catalog_fingerprint' or op == 'catalog_approval':
            return state['catalog']
        if op == 'package_fingerprint':
            return state['package']
        if op == 'intent_approval':
            return state['approval']
        if op == 'roles':
            return {r: list(m) for r, m in value.topology.roles}
        raise AssertionError('Unexpected host read port')

    base = dict(
        scope=asdict(intent.scope),
        catalog_fingerprint=intent.source_catalog_fingerprint,
        predecessor_fingerprint=None,
        catalog_wire=ports['read_catalog']().hex(),
        predecessor_wire=None,
        issued_at=intent.issued_at.isoformat(),
        expires_at=intent.expires_at.isoformat(),
    )
    store = tmp_path / 'native-package-writer'
    store.mkdir()
    monkeypatch.setattr(delivery, '_open_directory', lambda *a, **kw: os.open(store, os.O_RDONLY | os.O_DIRECTORY))
    return native, launch, base, intent, wire, rpc, state, store, calls, read['clock']


def test_native_job_prepares_and_publishes_exact_approved_package(phase_session):
    native, launch, base, intent, wire, rpc, state, store, calls, clock = phase_session
    request = dict(base, phase='prepare-package', intent_fingerprint=None, package_fingerprint=None, package_wire=None)
    reviewed = native.run_native_setup_phase(request, read_host=rpc, clock=clock)
    assert reviewed['intent_fingerprint'] == intent.fingerprint
    assert sha256(bytes.fromhex(reviewed['intent_wire'])).hexdigest() == intent.fingerprint
    assert reviewed['registered_count'] == 1 and not reviewed['execution_authorized']
    assert not list(store.iterdir())
    request = dict(
        base,
        phase='publish-package',
        intent_fingerprint=intent.fingerprint,
        package_fingerprint=state['package'],
        package_wire=wire.hex(),
    )
    published = native.run_native_setup_phase(request, read_host=rpc, clock=clock)
    assert published['state'] == 'published'
    assert (store / 'package.json').read_bytes() == wire
    assert native.run_native_setup_phase(request, read_host=rpc, clock=clock)['state'] == 'already-recorded'
    assert set(calls) <= {
        'scope',
        'custody',
        'owner',
        'pin',
        'origin',
        'policy',
        'catalog_fingerprint',
        'catalog_approval',
        'package_fingerprint',
        'intent_approval',
    }


@pytest.mark.parametrize('fault', ['approval', 'catalog', 'digest', 'execute', 'scope'])
def test_native_job_denies_unapproved_or_changed_phase_before_writer(phase_session, fault):
    native, _, base, intent, wire, rpc, state, store, _, clock = phase_session
    request = dict(
        base,
        phase='publish-package',
        intent_fingerprint=intent.fingerprint,
        package_fingerprint=state['package'],
        package_wire=wire.hex(),
    )
    if fault == 'approval':
        state['approval'] = None
    elif fault == 'catalog':
        state['catalog'] = 'f' * 64
    elif fault == 'digest':
        request['package_fingerprint'] = 'f' * 64
    elif fault == 'execute':
        request['phase'] = 'execute'
    else:
        request['scope'] = dict(request['scope'], connection_id=9999)
    with pytest.raises((ValueError, AutomationPilotDenied)):
        native.run_native_setup_phase(request, read_host=rpc, clock=clock)
    assert not list(store.iterdir())


def test_initial_owner_enrollment_phase_validates_sources_without_custody_or_activation(phase_session, monkeypatch):
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer import combined_native_source_owner_job as owner_job

    native, _, base, intent, _, rpc, state, store, calls, clock = phase_session
    journal = []
    monkeypatch.setattr(active, 'read_active_source_selection', lambda **kw: None)

    def enrollment(**ports):
        assert ports['read_enrollment_approval']() == intent.source_catalog_fingerprint
        assert ports['read_active_catalog_fingerprint']() is None
        journal.append('prepared')
        return owner_job.ManagedSourceEnrollment(
            intent.scope, intent.source_catalog_fingerprint, 'd' * 64, bytes.fromhex(base['catalog_wire'])
        )

    def read_enrollment(**ports):
        assert ports['read_enrollment_approval']() == intent.source_catalog_fingerprint
        assert journal == ['prepared']
        return owner_job.ManagedSourceEnrollment(
            intent.scope, intent.source_catalog_fingerprint, 'd' * 64, bytes.fromhex(base['catalog_wire'])
        )

    monkeypatch.setattr(owner_job, 'prepare_managed_source_enrollment', enrollment)
    monkeypatch.setattr(owner_job, 'read_prepared_managed_source_enrollment', read_enrollment)
    req = dict(base, phase='prepare-enrollment', intent_fingerprint=None, package_fingerprint=None, package_wire=None)
    result = native.run_native_setup_phase(req, read_host=rpc, clock=clock)
    assert result['state'] == 'enrollment_prepared' and result['registered_count'] == 1
    assert (
        native.run_native_setup_phase(dict(req, phase='read-enrollment'), read_host=rpc, clock=clock)['state']
        == 'enrollment_recorded'
    )
    assert journal == ['prepared']
    assert 'custody' not in calls and 'intent_approval' not in calls
    assert not list(store.iterdir())
    state['catalog'] = 'f' * 64
    with pytest.raises(AutomationPilotDenied):
        native.run_native_setup_phase(req, read_host=rpc, clock=clock)
    assert journal == ['prepared']


def test_native_source_receipt_delivery_has_no_custody_or_other_purpose_read(phase_session, monkeypatch):
    from scripts.devcontainer import combined_native_setup_host_job as host

    # The underlying receipt publication is separately exercised with real
    # signed immutable files and readback; the phase only passes these ports.
    native, launch, base, intent, _, rpc, state, store, calls, clock = phase_session
    purpose = 'dns_resolution'
    data = b'public fixture receipt'
    calls_seen = []

    def publish(receipt, *, purpose, scope, read_scope, read_expectation, read_native_pin, clock, excluded_keys):
        assert receipt == data and scope == intent.scope and purpose == 'dns_resolution'
        assert read_scope() == scope and read_expectation(purpose).source is not None
        assert read_native_pin('provider:' + purpose) is not None
        calls_seen.append(purpose)
        return 'published'

    monkeypatch.setattr(native.identity, 'publish_native_source_identity', publish)
    req = dict(
        base,
        phase='publish-source-identity',
        source_purpose=purpose,
        source_receipt_wire=data.hex(),
        intent_fingerprint=None,
        package_fingerprint=None,
        package_wire=None,
    )
    output = native.run_native_setup_phase(req, read_host=rpc, clock=clock)
    assert host.qualify_native_setup_result(req, output) == output
    assert output['receipt_fingerprint'] == sha256(data).hexdigest() and calls_seen == [purpose]
    assert 'custody' not in calls and 'intent_approval' not in calls
    state['catalog'] = 'f' * 64
    with pytest.raises(AutomationPilotDenied):
        native.run_native_setup_phase(req, read_host=rpc, clock=clock)
    for fault in (
        dict(req, source_purpose='other'),
        dict(req, source_receipt_wire='bad'),
        dict(req, phase='prepare-package'),
    ):
        with pytest.raises(ValueError):
            launch.validate_native_setup_request(fault)
    assert calls_seen == [purpose] and not list(store.iterdir())


def test_stock_renewal_job_adopts_exact_presigned_successor_without_custody(phase_session, renewal, monkeypatch):
    import json
    from datetime import datetime, timedelta

    from test_remote_technical_signed_handoff_4800 import _envelope

    from scripts.devcontainer import combined_native_source_owner_job as job

    native, _, base, intent, _, rpc, state, store, calls, clock = phase_session
    _, ports, journal, f, sign_state, _, _, selection = renewal
    predecessor = base['catalog_fingerprint']
    body = json.loads(bytes.fromhex(base['catalog_wire']))['payload']
    candidate = dict(body, expires_at=(datetime.fromisoformat(body['expires_at']) + timedelta(minutes=30)).isoformat())
    wire = _envelope(candidate, f['deployment'])
    digest = sha256(wire).hexdigest()
    req = dict(
        base,
        phase='prepare-renewal',
        catalog_fingerprint=digest,
        catalog_wire=wire.hex(),
        predecessor_fingerprint=predecessor,
        predecessor_wire=base['catalog_wire'],
        intent_fingerprint=None,
        package_fingerprint=None,
        package_wire=None,
    )
    state['catalog'] = digest

    def read(op, argument=None):
        if op == 'renewal_approval':
            return ports['read_renewal_approval']()
        return rpc(op, argument)

    original = job._fd_current
    monkeypatch.setattr(job, '_fd_current', lambda scope, key, role, fd: original(scope, key, 'writer', fd))
    active = selection['active']
    selection['active'] = None
    with pytest.raises(AutomationPilotDenied):
        native.run_native_setup_phase(req, read_host=read, clock=clock)
    assert not list(journal.iterdir())
    selection['active'] = active
    prepared = native.run_native_setup_phase(req, read_host=read, clock=clock)
    assert prepared['state'] == 'renewal_prepared' and prepared['registered_count'] == 1
    recovered = native.run_native_setup_phase(dict(req, phase='read-renewal'), read_host=read, clock=clock)
    assert recovered == dict(prepared, state='renewal_recorded')
    assert not sign_state['signs']
    assert (journal / job.SUCCESSOR).read_bytes() == wire
    assert 'custody' not in calls and 'roles' not in calls and 'intent_approval' not in calls
    assert not list(store.iterdir())


def test_stock_child_current_context_is_fresh_and_exact(phase_session):
    native, _, base, _, _, rpc, state, store, calls, clock = phase_session
    req = dict(base, phase='prepare-package', intent_fingerprint=None, package_fingerprint=None, package_wire=None)
    exact = dict(
        scope=base['scope'],
        catalog_fingerprint=base['catalog_fingerprint'],
        catalog_approval=base['catalog_fingerprint'],
        intent_approval=None,
        package_fingerprint=None,
    )
    observations = []

    def context():
        observations.append(True)
        return dict(exact, catalog_approval=state['catalog'])

    def live(op, arg=None):
        assert op not in ('scope', 'catalog_fingerprint', 'catalog_approval', 'intent_approval', 'package_fingerprint')
        return rpc(op, arg)

    result = native.run_native_setup_phase(req, read_host=live, read_context=context, clock=clock)
    assert result['state'] == 'approval_required' and len(observations) > 1
    assert not list(store.iterdir())
    state['catalog'] = 'f' * 64
    with pytest.raises(AutomationPilotDenied):
        native.run_native_setup_phase(req, read_host=live, read_context=context, clock=clock)
    with pytest.raises(AutomationPilotDenied):
        native.run_native_setup_phase(req, read_host=live, read_context=lambda: None, clock=clock)
    assert not list(store.iterdir())
