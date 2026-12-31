"""Renewal is due before earliest verified source receipt, never from a UI flag."""

import json
from datetime import timedelta
from hashlib import sha256

import pytest
from test_combined_native_installation_package_4800 import compose, draft
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _envelope

from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def renewal(owner_job, monkeypatch):
    from scripts.devcontainer import combined_native_installation_package as package
    from scripts.devcontainer import combined_native_setup_status_delivery as delivery
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer import combined_native_source_owner_job as job
    from scripts.devcontainer import combined_native_source_renewal_cycle as cycle

    _, reader, f, dirs, journal, state, common, sign = owner_job
    catalog = common['read_expected_fingerprint']()
    receipt_path = dirs['dns_resolution'] / reader.FILE
    receipt = json.loads(receipt_path.read_bytes())['payload']
    receipt_expires = _END - timedelta(seconds=15)
    wire = _envelope(dict(receipt, expires_at=receipt_expires.isoformat()), f['keys']['provider:dns_resolution'])
    receipt_path.write_bytes(wire)
    (dirs['dns_resolution'] / reader.COMMIT).write_bytes(reader._commit_bytes(wire))
    selection_ports = {k: v for k, v in common.items() if k not in ('read_native_pin', 'read_renewal_approval')}
    read_expectation = reader.bind_native_source_expectation_catalog(**selection_ports)
    f['ports']['read_provider_source'] = reader.bind_native_provider_source_reader(
        scope=f['scope'],
        read_scope=common['read_scope'],
        read_expectation=read_expectation,
        read_native_pin=common['read_native_pin'],
        clock=common['clock'],
        excluded_keys=(state['owner'], *f['excluded']),
    )
    f['ports']['read_source_catalog_fingerprint'] = common['read_expected_fingerprint']
    intent = draft(f)
    f['approved'] = intent.fingerprint
    installed = compose(f, intent)
    package_wire = package.public_package_wire(installed)
    package_ports = {k: v for k, v in f['ports'].items() if not k.startswith('sign_')}
    package_ports.update(intent=intent, expected_fingerprint=sha256(package_wire).hexdigest())

    def read_package(**kwargs):
        return package.qualify_public_package(package_wire, **kwargs)

    def roles():
        return dict(installed.topology.roles)

    monkeypatch.setattr(job, 'read_public_package', read_package)
    monkeypatch.setattr(delivery, 'read_public_package', read_package)
    raw = delivery.prepare_native_setup_status(package_read_ports=package_ports, read_role_mounts=roles)
    monkeypatch.setattr(cycle, 'read_installed_setup_status', lambda **kw: raw)
    record = active.NativeActiveSourceSelection(
        intent.scope,
        catalog,
        None,
        active.initial_enrollment_job_fingerprint(intent.scope, catalog),
        intent.fingerprint,
        package_ports['expected_fingerprint'],
        sha256(raw).hexdigest(),
    )
    selection = {'active': record}
    monkeypatch.setattr(active, 'read_active_source_selection', lambda **kw: selection['active'])
    ports = dict(**common, package_read_ports=package_ports, read_role_mounts=roles)
    return cycle, ports, journal, f, state, sign, receipt_expires, selection


def test_waiting_before_earliest_verified_receipt_expiry_never_signs(renewal):
    cycle, ports, journal, _, state, sign, expiry, _ = renewal
    result = cycle.run_managed_source_renewal_cycle(**ports, sign_owner=sign)
    assert result.state == 'scheduled'
    assert result.current_expires_at == expiry
    assert result.due_at < expiry
    assert not state['signs'] and not list(journal.iterdir())


def test_due_renewal_prepares_once_with_stable_expiry_and_no_activation(renewal):
    cycle, ports, _, f, state, sign, expiry, _ = renewal
    f['now'] = expiry - timedelta(seconds=5)
    result = cycle.run_managed_source_renewal_cycle(**ports, sign_owner=sign)
    assert result.state == 'prepared' and result.successor.state == 'prepared'
    assert result.successor.predecessor_fingerprint == ports['read_expected_fingerprint']()
    f['now'] += timedelta(seconds=1)
    replay = cycle.run_managed_source_renewal_cycle(**ports, sign_owner=sign)
    assert replay.successor == result.successor and result.next_expires_at == replay.next_expires_at
    assert len(state['signs']) == 1
    assert result.execution_authorized is result.mutation_authorized is False


@pytest.mark.parametrize('fault', ['expired', 'approval', 'active'])
def test_invalid_or_unapproved_due_renewal_never_signs(renewal, fault):
    cycle, ports, journal, f, state, sign, expiry, selection = renewal
    f['now'] = expiry - timedelta(seconds=5)
    if fault == 'expired':
        f['now'] = expiry
    elif fault == 'approval':
        state['approval'] = None
    else:
        selection['active'] = None
    if fault == 'approval':
        result = cycle.run_managed_source_renewal_cycle(**ports, sign_owner=sign)
        assert result.state == 'approval_required'
    else:
        with pytest.raises(AutomationPilotDenied):
            cycle.run_managed_source_renewal_cycle(**ports, sign_owner=sign)
    assert not state['signs'] and not list(journal.iterdir())
