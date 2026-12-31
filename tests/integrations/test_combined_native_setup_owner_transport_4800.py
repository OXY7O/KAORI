"""Protected host service exchanges public readback only with the fixed operator."""

import pytest
from test_combined_native_setup_job_4800 import phase_session as phase_session
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal


def ports_and_request(phase_session):
    from scripts.devcontainer import combined_native_setup_host_job as host

    _, _, base, intent, wire, rpc, state, _, _, clock = phase_session
    req = dict(
        base,
        phase='publish-package',
        intent_fingerprint=intent.fingerprint,
        package_fingerprint=state['package'],
        package_wire=wire.hex(),
    )
    owner = host.ProtectedNativeSetupHostPorts(
        read_scope=lambda: base['scope'],
        read_owner_authorities=lambda: (
            bytes.fromhex(rpc('owner')[0]),
            tuple(bytes.fromhex(k) for k in rpc('owner')[1]),
        ),
        read_native_pin=lambda role: rpc('pin', role),
        read_policy_generation=lambda: rpc('policy'),
        read_catalog_fingerprint=lambda: state['catalog'],
        read_catalog_approval=lambda: state['catalog'],
        read_intent_approval=lambda: state['approval'],
        read_package_fingerprint=lambda: state['package'],
        read_renewal_approval=lambda: None,
        read_role_mounts=lambda: pytest.fail('Never read outer role mount callback'),
    )
    return owner, req, state, clock


def test_outer_owner_read_accepts_only_public_exact_scope_and_pin(phase_session):
    from scripts.devcontainer import combined_native_setup_owner_transport as owner

    ports, req, state, clock = ports_and_request(phase_session)
    assert owner.owner_readback(req, ports, {'op': 'scope', 'argument': None}, clock=clock) == req['scope']
    assert (
        owner.owner_readback(req, ports, {'op': 'catalog_approval', 'argument': None}, clock=clock) == state['catalog']
    )
    assert owner.owner_readback(
        req, ports, {'op': 'pin', 'argument': 'witness:independent_clock_reference'}, clock=clock
    )
    for op, arg in [
        ('origin', '1' * 40),
        ('roles', None),
        ('custody', None),
        ('sign', None),
        ('run', None),
        ('pin', 'provider:bad'),
    ]:
        with pytest.raises(ValueError):
            owner.owner_readback(req, ports, {'op': op, 'argument': arg}, clock=clock)
    state['approval'] = None
    with pytest.raises(ValueError):
        owner.owner_readback(req, ports, {'op': 'scope', 'argument': None}, clock=clock)


def test_operator_result_never_reports_execution_or_full_preflight(phase_session):
    from scripts.devcontainer import combined_native_setup_owner_transport as owner

    _, req, _, _ = ports_and_request(phase_session)
    valid = dict(
        state='setup_required',
        registered_count=1,
        unavailable_count=3,
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    assert owner.qualify_owner_operation_result(req, valid) == valid
    for bad in (
        dict(valid, state='active'),
        dict(valid, execution_authorized=True),
        dict(valid, full_preflight_verified=True),
        dict(valid, token='not-public'),
    ):
        with pytest.raises(ValueError):
            owner.qualify_owner_operation_result(req, bad)


def test_operator_dispatch_is_exact_preparation_or_stock_install_only(phase_session, monkeypatch):
    from scripts.devcontainer import combined_native_setup_operator as operator
    from scripts.devcontainer import combined_native_setup_owner_transport as owner

    native, _, _, intent, _, rpc, _, _, _, clock = phase_session
    ports, install, _, _ = ports_and_request(phase_session)
    prepare = dict(
        install, phase='prepare-package', intent_fingerprint=None, package_fingerprint=None, package_wire=None
    )
    calls = []
    monkeypatch.setattr(operator.os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(operator, '_locks', lambda project: calls.append('locks'))

    def verify(req, *, checkout, ports):
        calls.append(req['phase'])
        assert ports.read_scope() == req['scope'] and len(ports.read_owner_authorities()[0]) == 32
        assert ports.read_native_pin('witness:independent_clock_reference') is not None
        return native.run_native_setup_phase(req, read_host=rpc, clock=clock)

    def install_stock(req, *, checkout, ports, clock):
        calls.append(req['phase'])
        assert ports.read_package_fingerprint() == req['package_fingerprint']
        assert ports.read_intent_approval() == intent.fingerprint
        return dict(
            state='setup_required',
            registered_count=1,
            unavailable_count=3,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )

    monkeypatch.setattr(operator.host, 'launch_native_setup_phase', verify)
    monkeypatch.setattr(operator, 'install_approved_native_setup_stock', install_stock)
    monkeypatch.setattr(
        'scripts.devcontainer.combined_native_review_mailbox.publish_current_setup_status', lambda *a, **kw: None
    )
    for req in (prepare, install):
        result = operator.run_owner_request(
            req,
            project=req['scope']['project'],
            checkout='/exact/checkout',
            read_owner=lambda op, arg: owner.owner_readback(req, ports, {'op': op, 'argument': arg}, clock=clock),
            clock=clock,
        )
        assert result['execution_authorized'] is False
        assert result['state'] == ('approval_required' if req is prepare else 'setup_required')
    assert calls == ['locks', 'prepare-package', 'locks', 'publish-package']
    with pytest.raises(ValueError):
        operator.run_owner_request(
            dict(install, phase='activate-package', package_wire=None),
            project=install['scope']['project'],
            checkout='/exact/checkout',
            read_owner=lambda *args: pytest.fail('unexpected owner read'),
            clock=clock,
        )


def test_scoped_context_read_collapses_nested_guard_roundtrips_without_caching(phase_session):
    from dataclasses import replace

    from scripts.devcontainer import combined_native_setup_host_job as host
    from scripts.devcontainer import combined_native_setup_owner_transport as owner

    ports, req, state, clock = ports_and_request(phase_session)
    calls = []

    def live_context():
        calls.append('check')
        return owner.owner_readback(req, ports, {'op': 'current_context', 'argument': None}, clock=clock)

    def no_nested():
        pytest.fail('A complete independently qualified context must not trigger nested reads')

    local = replace(
        ports,
        read_scope=no_nested,
        read_catalog_fingerprint=no_nested,
        read_catalog_approval=no_nested,
        read_intent_approval=no_nested,
        read_package_fingerprint=no_nested,
        read_current_context=live_context,
    )
    expected = host.require_current_context(req, local)
    assert expected == {
        'scope': req['scope'],
        'catalog_fingerprint': req['catalog_fingerprint'],
        'catalog_approval': req['catalog_fingerprint'],
        'intent_approval': req['intent_fingerprint'],
        'package_fingerprint': req['package_fingerprint'],
    }
    assert calls == ['check']
    assert host.require_current_context(req, local) == expected and calls == ['check', 'check']
    state['approval'] = None
    with pytest.raises(ValueError):
        host.require_current_context(req, local)
    with pytest.raises(ValueError):
        host.require_current_context(req, replace(local, read_current_context=lambda: dict(expected, scope={})))
    with pytest.raises(ValueError):
        owner.owner_readback(req, ports, {'op': 'current_context', 'argument': 'arbitrary'}, clock=clock)
