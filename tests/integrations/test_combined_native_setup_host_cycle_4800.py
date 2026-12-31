"""A single protected owner install pass, never a retry after ambiguity."""

import pytest
from test_combined_native_setup_job_4800 import phase_session as phase_session
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal


@pytest.fixture
def cycle(phase_session, monkeypatch):
    from scripts.devcontainer import combined_native_setup_host_cycle as cycle
    from scripts.devcontainer import combined_native_setup_host_job as host

    _, _, base, intent, wire, rpc, state, _, _, clock = phase_session
    request = dict(
        base,
        phase='publish-package',
        intent_fingerprint=intent.fingerprint,
        package_fingerprint=state['package'],
        package_wire=wire.hex(),
    )
    calls = []
    scope = base['scope']
    actual_roles = {}
    fault = {'stage': None}
    ports = host.ProtectedNativeSetupHostPorts(
        read_scope=lambda: scope,
        read_owner_authorities=lambda: rpc('owner'),
        read_native_pin=lambda r: rpc('pin', r),
        read_policy_generation=lambda: rpc('policy'),
        read_catalog_fingerprint=lambda: state['catalog'],
        read_catalog_approval=lambda: state['catalog'],
        read_intent_approval=lambda: state['approval'],
        read_package_fingerprint=lambda: state['package'],
        read_renewal_approval=lambda: None,
        read_role_mounts=lambda: actual_roles,
    )
    planned_roles = rpc('roles')

    def launch(req, *, checkout, ports):
        phase = req['phase']
        calls.append(phase)
        assert req == dict(request, phase=phase, package_wire=wire.hex() if phase == 'publish-package' else None)
        if fault['stage'] == phase:
            raise ValueError('fixture failure')
        states = {
            'publish-package': 'published',
            'read-package': 'package_recorded',
            'publish-status': 'published',
            'activate-package': 'activation_recorded',
            'select-package': 'active',
            'read-installed-package': 'setup_required',
        }
        result = dict(
            state=states[phase],
            registered_count=1,
            unavailable_count=3,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )
        if phase == 'read-package':
            result['roles'] = planned_roles
        if fault['stage'] == 'drift' and phase == 'publish-package':
            state['approval'] = None
        if fault['stage'] == 'counts' and phase == 'publish-status':
            result.update(registered_count=2, unavailable_count=2)
        return result

    monkeypatch.setattr(cycle.host, 'launch_native_setup_phase', launch)
    monkeypatch.setattr(cycle.host, '_require_host_context', lambda scope, checkout: scope)
    monkeypatch.setattr(cycle.host, '_locks', lambda scope: None)

    def prepare_mounts(mounts):
        calls.append('directories')
        assert len(mounts) == 2 and all('readonly' not in x for x in mounts)
        assert all('/combined-independent-witness/' in x for x in mounts)

    def install_roles(roles):
        calls.append('roles')
        assert roles == planned_roles
        if fault['stage'] != 'wrong_roles':
            actual_roles.update(roles)

    session = cycle.ProtectedNativeSetupCyclePorts(
        host=ports, prepare_public_directories=prepare_mounts, install_public_role_mounts=install_roles, clock=clock
    )
    return cycle, request, session, calls, state, fault


def test_exact_owner_cycle_orders_publication_mount_readback_and_active_selection(cycle):
    module, req, ports, calls, _, _ = cycle
    result = module.install_approved_native_setup(req, checkout='/home/fixture/KAORI', ports=ports)
    assert calls == [
        'directories',
        'publish-package',
        'read-package',
        'roles',
        'publish-status',
        'activate-package',
        'select-package',
        'read-installed-package',
    ]
    assert result['state'] == 'setup_required' and result['registered_count'] == 1
    assert result['execution_authorized'] is False and result['full_preflight_verified'] is False


@pytest.mark.parametrize(
    ('fault', 'last'),
    [
        ('drift', 'publish-package'),
        ('wrong_roles', 'roles'),
        ('counts', 'publish-status'),
        ('activate-package', 'activate-package'),
        ('select-package', 'select-package'),
    ],
)
def test_owner_cycle_never_progresses_after_drift_or_ambiguous_phase(cycle, fault, last):
    module, req, ports, calls, _, inject = cycle
    inject['stage'] = fault
    with pytest.raises(ValueError):
        module.install_approved_native_setup(req, checkout='/home/fixture/KAORI', ports=ports)
    assert calls[-1] == last and calls.count(last) == 1
    assert 'read-installed-package' not in calls


def test_unapproved_package_denied_before_any_mount_creation(cycle):
    module, req, ports, calls, state, _ = cycle
    state['approval'] = None
    with pytest.raises(ValueError):
        module.install_approved_native_setup(req, checkout='/home/fixture/KAORI', ports=ports)
    assert calls == []
