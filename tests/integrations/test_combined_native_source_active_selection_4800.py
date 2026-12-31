"""Protected active catalog compare-and-select; simulated qualified setup records."""

from dataclasses import replace

import pytest
from test_combined_native_source_identity_4800 import package_fixture as package_fixture
from test_combined_native_source_identity_4800 import prepared as prepared
from test_combined_native_source_identity_4800 import witness_fixture as witness_fixture

from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def active_store(package_fixture, monkeypatch, tmp_path):
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer import combined_native_source_owner_job as job

    scope = package_fixture['scope']
    path = tmp_path / 'active-store'
    path.mkdir()
    monkeypatch.setattr(active, 'WRITER', path)
    monkeypatch.setattr(active, 'READER', path)
    monkeypatch.setattr(active, '_require_mount', lambda *a, **kw: None)
    original = active._fd_current

    def fixture_fd(actual_scope, role, fd):
        original(actual_scope, 'writer', fd)  # unit fixture directory; actual RO mount is tested separately

    monkeypatch.setattr(active, '_fd_current', fixture_fd)
    state = {'value': job.ManagedSourceActivation(scope, None, '1' * 64, '2' * 64, '3' * 64, '4' * 64)}
    monkeypatch.setattr(active, 'read_managed_source_enrollment_activation', lambda **kw: state['value'])
    monkeypatch.setattr(active, 'read_managed_source_activation', lambda **kw: state['value'])
    return active, job, scope, path, state


def test_select_initial_then_exact_successor_preserves_previous_records(active_store):
    active, job, scope, path, state = active_store
    assert active.read_active_source_selection(scope=scope, read_scope=lambda: scope) is None
    first = active.select_managed_source_generation(
        scope=scope, read_scope=lambda: scope, activation_ports={}, initial=True
    )
    assert first.catalog_fingerprint == '1' * 64
    assert first.predecessor_fingerprint is None
    assert active.read_active_source_selection(scope=scope, read_scope=lambda: scope) == first
    state['value'] = job.ManagedSourceActivation(scope, '1' * 64, '5' * 64, '6' * 64, '7' * 64, '8' * 64)
    next_value = active.select_managed_source_generation(
        scope=scope, read_scope=lambda: scope, activation_ports={}, initial=False
    )
    assert next_value.catalog_fingerprint == '5' * 64 and next_value.predecessor_fingerprint == '1' * 64
    assert active.read_active_source_selection(scope=scope, read_scope=lambda: scope) == next_value
    assert (path / active._record_name(first.catalog_fingerprint)).is_file()
    assert (
        active.select_managed_source_generation(
            scope=scope, read_scope=lambda: scope, activation_ports={}, initial=False
        )
        == next_value
    )
    state['value'] = job.ManagedSourceActivation(scope, '1' * 64, '9' * 64, '2' * 64, '3' * 64, '4' * 64)
    with pytest.raises(AutomationPilotDenied):
        active.select_managed_source_generation(
            scope=scope, read_scope=lambda: scope, activation_ports={}, initial=False
        )
    assert active.read_active_source_selection(scope=scope, read_scope=lambda: scope) == next_value


def test_partial_initial_activation_does_not_look_like_absence_and_exact_recovery_possible(active_store, monkeypatch):
    active, _, scope, path, _ = active_store
    commit = active._replace_active
    monkeypatch.setattr(active, '_replace_active', lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(AutomationPilotDenied):
        active.select_managed_source_generation(
            scope=scope, read_scope=lambda: scope, activation_ports={}, initial=True
        )
    assert not (path / active.ACTIVE).exists() and (path / active._record_name('1' * 64)).is_file()
    with pytest.raises(AutomationPilotDenied):
        active.read_active_source_selection(scope=scope, read_scope=lambda: scope)
    monkeypatch.setattr(active, '_replace_active', commit)
    result = active.select_managed_source_generation(
        scope=scope, read_scope=lambda: scope, activation_ports={}, initial=True
    )
    assert result.catalog_fingerprint == '1' * 64
    assert active.read_active_source_selection(scope=scope, read_scope=lambda: scope) == result


def test_selector_rejects_unverified_or_foreign_activation(active_store):
    active, _, scope, path, state = active_store
    state['value'] = replace(state['value'], execution_authorized=True)
    with pytest.raises(AutomationPilotDenied):
        active.select_managed_source_generation(
            scope=scope, read_scope=lambda: scope, activation_ports={}, initial=True
        )
    assert not list(path.iterdir())


def test_interrupted_successor_refuses_stale_current_and_restores_only_exact_record(active_store, monkeypatch):
    active, job, scope, path, state = active_store
    first = active.select_managed_source_generation(
        scope=scope, read_scope=lambda: scope, activation_ports={}, initial=True
    )
    state['value'] = job.ManagedSourceActivation(
        scope, first.catalog_fingerprint, '5' * 64, '6' * 64, '7' * 64, '8' * 64
    )
    commit = active._replace_active
    monkeypatch.setattr(active, '_replace_active', lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(AutomationPilotDenied):
        active.select_managed_source_generation(
            scope=scope, read_scope=lambda: scope, activation_ports={}, initial=False
        )
    with pytest.raises(AutomationPilotDenied):
        active.read_active_source_selection(scope=scope, read_scope=lambda: scope)
    monkeypatch.setattr(active, '_replace_active', commit)
    state['value'] = replace(state['value'], successor_fingerprint='9' * 64)
    with pytest.raises(AutomationPilotDenied):
        active.select_managed_source_generation(
            scope=scope, read_scope=lambda: scope, activation_ports={}, initial=False
        )
    state['value'] = replace(state['value'], successor_fingerprint='5' * 64)
    result = active.select_managed_source_generation(
        scope=scope, read_scope=lambda: scope, activation_ports={}, initial=False
    )
    assert result.catalog_fingerprint == '5' * 64
    assert active.read_active_source_selection(scope=scope, read_scope=lambda: scope) == result
    assert (path / active._record_name(first.catalog_fingerprint)).is_file()


def test_activation_drift_before_cas_preserves_previous_pointer(active_store, monkeypatch):
    active, job, scope, path, state = active_store
    first = active.select_managed_source_generation(
        scope=scope, read_scope=lambda: scope, activation_ports={}, initial=True
    )
    previous = (path / active.ACTIVE).read_bytes()
    state['value'] = job.ManagedSourceActivation(
        scope, first.catalog_fingerprint, '5' * 64, '6' * 64, '7' * 64, '8' * 64
    )
    commit = active._replace_active

    def stale(fd, raw, verify):
        state['value'] = replace(state['value'], status_fingerprint='9' * 64)
        return commit(fd, raw, verify)

    monkeypatch.setattr(active, '_replace_active', stale)
    with pytest.raises(AutomationPilotDenied):
        active.select_managed_source_generation(
            scope=scope, read_scope=lambda: scope, activation_ports={}, initial=False
        )
    assert (path / active.ACTIVE).read_bytes() == previous
