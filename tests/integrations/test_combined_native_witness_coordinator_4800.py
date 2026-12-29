"""Source-only private choreography; native providers remain fixture identities."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_combined_native_provider_registration_4800 import registry
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_combined_native_witness_producer_4800 import provider_wires
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS

from app.bootstrap.combined_technical_witness_readback import ProtectedCombinedWitnessReadback
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_witness_coordinator as coordinator
from scripts.devcontainer import combined_native_witness_installer as installer


@pytest.fixture
def lifecycle(prepared, monkeypatch):
    f = prepared
    calls = []
    state = {'now': _NOW + timedelta(seconds=1), 'installed': f['installation'], 'publication': None, 'fault': None}
    wires = provider_wires(f)
    authority = SimpleNamespace(
        result_root_key=f['root'].public_key().public_bytes_raw(),
        reviewer_key=b'r' * 32,
        evidence=SimpleNamespace(observer_key=b'o' * 32, maker_key=b'm' * 32, checker_key=b'c' * 32),
    )
    opened = SimpleNamespace(
        start=SimpleNamespace(
            authority=SimpleNamespace(root_public_key=authority.result_root_key, receipt_wire=f['receipt']),
            started_at=_NOW,
        )
    )
    started = SimpleNamespace(started_at=_NOW, attempt=SimpleNamespace(consumed=SimpleNamespace(expires_at=_END)))

    def receipt(**kwargs):
        calls.append('provider')
        return wires.get(kwargs['purpose'])

    def write_evidence(project, publication, *, read_current):
        assert read_current() == publication
        calls.append('evidence')
        state['publication'] = publication
        if state['fault'] == 'publication':
            raise RuntimeError('uncertain write')
        return 'published'

    def write_authority(project, publication, *, read_current):
        assert read_current() == publication
        assert state['publication'] == publication
        calls.append('authority')
        return 'published'

    def readback(**kwargs):
        calls.append('readback')
        p = state['publication']
        if p is None or state['fault'] == 'readback':
            return None
        from hashlib import sha256

        from app.infrastructure_automation.remote_combined_technical_witness_authority import CombinedWitnessAppointment

        raw = p.authority_files[0][1]
        return ProtectedCombinedWitnessReadback(
            CombinedWitnessAppointment(raw, sha256(raw).hexdigest(), p.root_public_key),
            b''.join(raw for _, raw in p.evidence_files),
        )

    def appointment_sign(statement):
        calls.append('appointment')
        return f['keys']['appointment'].sign(statement)

    monkeypatch.setattr(coordinator, 'require_native_provider_mounts', lambda project: None)
    monkeypatch.setattr(coordinator, 'read_native_provider_receipt', receipt)
    monkeypatch.setattr(coordinator, 'read_protected_combined_witnesses', readback)

    def current_registry():
        return registry(f, state['installed'], tuple(sorted(wires)), clock=lambda: state['now'])

    def topology():
        return installer.prepare_native_witness_topology(
            state['installed'],
            current_registry(),
            read_installation=lambda: state['installed'],
            read_registry=current_registry,
            clock=lambda: state['now'],
            policy_generation=f['context'].dns_policy_ref,
        )

    class ProviderGroup:
        read_registrations = staticmethod(current_registry)

        def begin(self, request):
            calls.append('provider-begin')
            assert request.binding == f['binding']
            return tuple(sorted(wires))

        def finalize(self, request, wire):
            calls.append('provider-finalize')
            assert request.binding == f['binding'] and wire == f['result']
            return tuple(sorted(wires))

        def abort(self):
            calls.append('provider-abort')
            return True

    c = coordinator.NativeWitnessCoordinator(
        read_installation=lambda: state['installed'],
        read_context=lambda a, b, t: f['context'],
        sign_appointment=appointment_sign,
        sign_witness=lambda purpose, statement: f['keys']['witness:' + purpose].sign(statement),
        publish_evidence=write_evidence,
        publish_authority=write_authority,
        provider_group=ProviderGroup(),
        read_topology=topology,
        read_role_mounts=lambda: dict(topology().roles),
        clock=lambda: state['now'],
    )
    return f, c, opened, started, authority, state, wires, calls


def prepare(lifecycle):
    f, c, opened, started, authority, state, wires, calls = lifecycle
    return c.prepare(f['binding'], _TARGETS, opened, started, lambda: authority)


def test_appointment_before_collection_and_independent_readback_after_publication(lifecycle):
    f, c, opened, started, authority, state, wires, calls = lifecycle
    appointment = prepare(lifecycle)
    assert calls == ['appointment', 'provider-begin']
    state['now'] = _NOW + timedelta(seconds=3)
    assert c.complete(appointment, f['result']) is not None
    assert calls.count('appointment') == 1
    assert [x for x in calls if x != 'provider'] == [
        'appointment',
        'provider-begin',
        'readback',
        'provider-finalize',
        'evidence',
        'authority',
        'readback',
    ]


@pytest.mark.parametrize('fault', ['publication', 'readback', 'changed-installation'])
def test_uncertain_publication_not_retried(lifecycle, fault):
    f, c, opened, started, authority, state, wires, calls = lifecycle
    p = prepare(lifecycle)
    state['now'] = _NOW + timedelta(seconds=3)
    state['fault'] = fault
    if fault == 'changed-installation':
        state['installed'] = replace(f['installation'], fingerprint='a' * 64)
    with pytest.raises(AutomationPilotDenied):
        c.complete(p, f['result'])
    assert calls.count('evidence') <= 1
    assert calls.count('authority') <= 1


def test_absent_provider_receipts_never_generate_publication(lifecycle):
    f, c, opened, started, authority, state, wires, calls = lifecycle
    wires.clear()
    p = prepare(lifecycle)
    state['now'] = _NOW + timedelta(seconds=3)
    assert c.complete(p, f['result']) is None
    assert [x for x in calls if x != 'provider'] == [
        'appointment',
        'provider-begin',
        'readback',
        'provider-finalize',
        'readback',
    ]


def test_malformed_provider_mount_refuses_before_appointment(lifecycle, monkeypatch):
    f, c, opened, started, authority, state, wires, calls = lifecycle

    def absent(project):
        raise AutomationPilotDenied('fixture unqualified mount')

    monkeypatch.setattr(coordinator, 'require_native_provider_mounts', absent)
    with pytest.raises(AutomationPilotDenied):
        prepare(lifecycle)
    assert 'appointment' not in calls


def test_abort_after_pre_collection_appointment_closes_registered_sources(lifecycle):
    f, c, opened, started, authority, state, wires, calls = lifecycle
    prepare(lifecycle)
    assert c.abort()
    assert calls == ['appointment', 'provider-begin', 'provider-abort']
    assert c.abort()
    assert calls.count('provider-abort') == 1


def test_registered_provider_disappearing_after_start_is_not_unknown(lifecycle):
    f, c, opened, started, authority, state, wires, calls = lifecycle
    p = prepare(lifecycle)
    wires.pop('dns_resolution')
    state['now'] = _NOW + timedelta(seconds=3)
    with pytest.raises(AutomationPilotDenied):
        c.complete(p, f['result'])
    assert 'evidence' not in calls


def test_unqualified_installer_topology_refuses_before_any_appointment(lifecycle):
    f, c, opened, started, authority, state, wires, calls = lifecycle
    c.read_role_mounts = lambda: {}
    with pytest.raises(AutomationPilotDenied):
        prepare(lifecycle)
    assert 'appointment' not in calls
