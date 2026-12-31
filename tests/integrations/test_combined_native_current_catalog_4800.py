"""Current provider catalog comes from the selected immutable owner journal, not caller inputs."""

from dataclasses import replace

import pytest
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal

from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def current_catalog(renewal, monkeypatch):
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer import combined_native_source_owner_job as job

    cycle, ports, journal, _, _, _, _, selection = renewal
    enrollment = {
        k: v
        for k, v in ports.items()
        if k not in ('read_renewal_approval', 'read_native_pin', 'package_read_ports', 'read_role_mounts')
    }
    enrollment.update(
        read_enrollment_approval=ports['read_expected_fingerprint'], read_active_catalog_fingerprint=lambda: None
    )
    job.prepare_managed_source_enrollment(**enrollment)
    monkeypatch.setattr(job, 'read_installed_setup_status', cycle.read_installed_setup_status)
    job.commit_managed_source_enrollment_activation(
        **enrollment,
        read_native_pin=ports['read_native_pin'],
        package_read_ports=ports['package_read_ports'],
        read_role_mounts=ports['read_role_mounts'],
    )
    original = job._fd_current
    monkeypatch.setattr(job, '_fd_current', lambda scope, key, role, fd: original(scope, key, 'writer', fd))
    args = {k: ports[k] for k in ('scope', 'read_scope', 'read_owner_key', 'clock', 'excluded_keys')}
    return active, job, journal, args, selection, ports


def test_current_catalog_verified_from_exact_selected_journal(current_catalog):
    active, _, _, args, selection, ports = current_catalog
    result = active.read_current_active_source_catalog(**args)
    assert result.wire == ports['read_catalog']()
    assert result.selection == selection['active']
    assert result.execution_authorized is False
    bound = active.bind_current_active_source_catalog(**args)
    assert bound['read_catalog']() == result.wire
    assert bound['read_catalog_fingerprint']() == result.selection.catalog_fingerprint


@pytest.mark.parametrize('fault', ['stale', 'claim', 'commit', 'activation'])
def test_current_catalog_refuses_wrong_generation_or_incomplete_journal(current_catalog, fault):
    active, job, journal, args, selection, _ = current_catalog
    if fault == 'stale':
        selection['active'] = replace(selection['active'], catalog_fingerprint='f' * 64)
    else:
        file = journal / {'claim': job.CLAIM, 'commit': job.COMMIT, 'activation': job.ACTIVATION}[fault]
        file.chmod(0o644)
        file.write_bytes(b'{}')
        file.chmod(0o444)
    with pytest.raises(AutomationPilotDenied):
        active.read_current_active_source_catalog(**args)


def test_active_catalog_rebinds_actual_receipt_reader_not_generic_callback(current_catalog):
    active, _, _, _, selection, ports = current_catalog
    package = ports['package_read_ports']
    expected = package['intent'].sources[0]

    def disallowed(*a, **kw):
        raise AssertionError('Generic source reader must never be consumed')

    rebound = active.bind_active_source_package_read_ports(
        dict(package, read_provider_source=disallowed, read_source_catalog_fingerprint=disallowed)
    )
    assert rebound['read_source_catalog_fingerprint']() == selection['active'].catalog_fingerprint
    assert rebound['read_provider_source']('dns_resolution') == expected
    assert rebound['read_provider_source']('privileged_identity') is None
    selection['active'] = None
    with pytest.raises(AutomationPilotDenied):
        rebound['read_provider_source']('dns_resolution')


def test_bound_reader_rechecks_exact_public_journal_without_requalifying_signatures_every_callback(
    current_catalog, monkeypatch
):
    active, job, journal, args, selection, ports = current_catalog
    bound = active.bind_current_active_source_catalog(**args)

    def unexpected(*a, **kw):
        raise AssertionError('Stable byte-for-byte committed journal must not repeat full validation')

    monkeypatch.setattr(active, 'read_current_active_source_catalog', unexpected)
    for _ in range(3):
        assert bound['read_catalog']() == ports['read_catalog']()
        assert bound['read_catalog_fingerprint']() == selection['active'].catalog_fingerprint
    marker = journal / job.ACTIVATION
    marker.chmod(0o644)
    marker.write_bytes(b'{}')
    marker.chmod(0o444)
    with pytest.raises(AutomationPilotDenied):
        bound['read_catalog']()
