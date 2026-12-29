"""Source-only combined owner composition, no live dispatch in these tests."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from scripts.devcontainer import worker_combined_technical_native_controller as subject
from scripts.devcontainer.result_live_launcher import LiveResultDeployment
from scripts.devcontainer.worker_combined_technical_parent import CombinedParentOutcome

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
REQ = '5' * 64
PIN = '6' * 64


def plan():
    return LiveResultDeployment(PROJECT, 2, 'b' * 40, 'sha256:' + 'c' * 64, 'd' * 64, 'sha256:' + 'e' * 64)


def test_combined_plan_exact_operation_and_distinct_from_facts():
    candidate = subject.CombinedDeploymentPlan(plan())
    assert subject.decode_combined_plan(candidate.encode()) == candidate
    assert candidate.fingerprint != plan().fingerprint
    with pytest.raises(ValueError):
        subject.decode_combined_plan(plan().encode())
    with pytest.raises(ValueError):
        subject.decode_combined_plan(
            candidate.encode().replace(b'automation_kubespray_combined_technical_preflight', b'anything_else')
        )
    with pytest.raises(ValueError):
        subject.decode_combined_plan(candidate.encode() + b' ')


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'bad-request',
        'plan',
        'source',
        'broker',
        'full-ready',
        'full-archive-pending',
        'full-archive-unqualified',
        'full-refused',
        'registry',
        'gate',
        'prepare',
        'prepare-unknown',
        'execute',
        'execute-unknown',
        'bound-close',
    ],
)
def test_protected_composition_has_one_exact_cleanup_owner(monkeypatch, fault):
    calls = []
    candidate = subject.CombinedDeploymentPlan(plan())
    bound = SimpleNamespace(project=PROJECT, connection_id=2, source=plan().source, image='sha256:' + 'f' * 64)
    bound.require_current = lambda: calls.append('current')

    def close_bound():
        calls.append('bound-close')
        return fault != 'bound-close'

    bound.close = close_bound
    if fault == 'source':
        bound.source = 'f' * 40

    def read_plan(project, connection):
        calls.append('plan')
        assert (project, connection) == (PROJECT, 2)
        if fault == 'plan':
            raise ValueError()
        return candidate

    def prepare_bound(project, connection, **kw):
        calls.append('binding')
        assert (project, connection) == (PROJECT, 2) and kw == {'persistent_scope': True, 'native_identity': True}
        return bound

    def qualify(project, actual):
        calls.append('qualify')
        assert project == PROJECT and actual is bound
        return SimpleNamespace(appointment=object(), transport=object(), current=lambda: True)

    def pin(project, source):
        assert (project, source) == (PROJECT, plan().source)
        calls.append('installed-pin')
        return PIN

    def mounted_pin():
        calls.append('mounted-pin')
        return '7' * 64 if fault == 'broker' else PIN

    def gate_binding(deployment):
        calls.append('gate-binding')
        assert deployment == plan()
        return SimpleNamespace(launch_nonce='8' * 64, project=PROJECT, image=plan().gate_image)

    class Registry:
        closed = False

        def __init__(self, actual, reservation, request, *, clock):
            calls.append('registry-init')
            assert actual is bound and request == REQ and reservation.nonce == '8' * 64

        def prepare_public(self, deadline):
            calls.append('registry-prepare')
            if fault == 'registry':
                raise ValueError()

        def close(self, deadline):
            assert not self.closed
            self.closed = True
            calls.append('registry-close')
            return True

    class Gate:
        def __init__(self, value):
            calls.append('gate-init')
            self.binding = value
            self.identifier = None

        def __enter__(self):
            calls.append('gate-enter')
            if fault == 'gate':
                raise ValueError()
            self.identifier = '9' * 64
            return self

        def close(self):
            assert self.identifier is not None
            calls.append('gate-close')
            self.identifier = None

    class Supervisor:
        closed = False
        cleanup_verified = None
        review_capture = object()

        def __init__(self, actual, reservation, gate, request, registry, *, read_pins, read_broker_pin, clock, **kw):
            calls.append('supervisor-init')
            assert actual is bound and request == REQ and reservation.nonce == gate.binding.launch_nonce
            assert read_pins() == ('pins', 'roots') and read_broker_pin() == PIN
            assert ('witness_coordinator' in kw) == (fault in ('full-ready', 'full-archive-pending'))
            if fault in ('full-ready', 'full-archive-pending'):
                assert kw['witness_coordinator'] is full_coordinator
            self.registry, self.gate = registry, gate

        def prepare(self):
            calls.append('supervisor-prepare')
            if fault in ('prepare', 'prepare-unknown'):
                self.close()
                raise ValueError()

        def execute(self):
            calls.append('supervisor-execute')
            if fault == 'execute':
                raise ValueError()
            if fault == 'execute-unknown':
                self.close()
                return CombinedParentOutcome('reconciliation_required', 'role-cleanup')
            self.close()
            return CombinedParentOutcome('partial_recorded', 'complete', True, 'a' * 64)

        def close(self):
            assert not self.closed
            self.closed = True
            calls.append('supervisor-close')
            self.gate.close()
            self.registry.close(datetime.now(UTC))
            self.cleanup_verified = fault not in ('prepare-unknown', 'execute-unknown')
            return self.cleanup_verified

    monkeypatch.setattr(subject, 'read_combined_admitted_plan', read_plan)
    monkeypatch.setattr(subject, 'prepare_ledger_binding', prepare_bound)
    monkeypatch.setattr(subject, '_qualify_binding', qualify)
    monkeypatch.setattr(subject, 'qualify_artifacts', lambda deployment, transport: calls.append('artifacts'))
    monkeypatch.setattr(subject, 'broker_pin', pin)
    monkeypatch.setattr(subject, 'read_broker_public_pin', mounted_pin)
    monkeypatch.setattr(subject, 'read_native_owner_pins', lambda p, image: ('pins', 'roots'))
    monkeypatch.setattr(subject, 'exact_gate_binding', gate_binding)
    monkeypatch.setattr(subject, 'PreparedCombinedRegistry', Registry)
    monkeypatch.setattr(subject, 'ResultNetworkGate', Gate)
    monkeypatch.setattr(subject, 'PreparedCombinedSupervisor', Supervisor)

    if fault in ('full-ready', 'full-archive-pending', 'full-archive-unqualified', 'full-refused'):
        from scripts.devcontainer import combined_native_full_controller_ports as full

        full_coordinator = SimpleNamespace(full_preparation=object())
        full_ports = object.__new__(full.ProtectedFullNativeControllerPorts)

        def prequalify(*, bound, deployment, request_fingerprint, ports, read_deployment, clock):
            calls.append('full-preparation')
            assert (deployment, request_fingerprint, ports) == (candidate, REQ, full_ports)
            if fault == 'full-refused':
                raise ValueError('fixture missing independent provider')
            return full_coordinator

        monkeypatch.setattr(subject, 'prepare_protected_full_coordinator', prequalify)

        def bind_readers(actual, preparation, request, *, clock):
            assert actual is bound and preparation is full_coordinator.full_preparation and request == REQ
            calls.append('full-reader-bind')
            return bound

        monkeypatch.setattr(subject, 'bind_full_native_readers', bind_readers)

        from scripts.devcontainer.combined_completed_review_archive import CompletedReviewArchive

        def prepare_archive(actual):
            assert actual is bound
            calls.append('archive-storage')
            if fault == 'full-archive-unqualified':
                raise ValueError('fixture storage unavailable')

        def archive(actual, captured, *, read_pins, clock):
            assert actual is bound and captured is Supervisor.review_capture
            assert calls[-1] == 'registry-close'
            calls.append('archive-review')
            if fault == 'full-archive-pending':
                return CompletedReviewArchive('review-pending')
            return CompletedReviewArchive('recorded', True, True, '2' * 64, '3' * 64)

        monkeypatch.setattr(subject, 'prepare_archive_directory', prepare_archive)
        monkeypatch.setattr(subject, 'invoke_archive_review', archive)
        result = subject.run_protected_full_combined_controller(PROJECT, 2, REQ, installed_ports=full_ports)
        assert calls.count('full-preparation') == 1
        if fault == 'full-refused':
            assert 'registry-init' not in calls and 'gate-enter' not in calls
            assert result.stage == 'full-native-preparation'
        elif fault == 'full-archive-unqualified':
            assert result.stage == 'archive-storage'
            assert 'registry-init' not in calls and 'archive-review' not in calls
        else:
            assert (
                calls.index('full-preparation')
                < calls.index('archive-storage')
                < calls.index('registry-init')
                < calls.index('gate-enter')
            )
            assert calls.count('archive-review') == 1
    else:
        result = subject.run_combined_controller(PROJECT, 2, 'invalid' if fault == 'bad-request' else REQ)
    if fault in (None, 'full-ready', 'full-archive-pending'):
        stage = (
            'complete'
            if fault is None
            else 'review-archive-recorded'
            if fault == 'full-ready'
            else 'review-archive-pending'
        )
        assert result == CombinedParentOutcome('partial_recorded', stage, True, 'a' * 64)
        assert calls.count('supervisor-execute') == 1
    else:
        assert result.status != 'partial_recorded'
    if fault in ('bad-request', 'plan'):
        assert 'binding' not in calls and 'registry-init' not in calls
    if fault in ('source', 'broker'):
        assert 'registry-init' not in calls and 'gate-enter' not in calls
    if fault == 'registry':
        assert 'gate-enter' not in calls and calls.count('registry-close') == 1
    if fault in ('gate', 'prepare-unknown', 'execute', 'execute-unknown', 'bound-close'):
        assert result.status == 'reconciliation_required'
    if fault == 'gate':
        assert calls.count('gate-enter') == 1 and 'gate-close' not in calls
    if fault in ('prepare', 'prepare-unknown'):
        assert 'supervisor-execute' not in calls
    if 'binding' in calls:
        assert calls.count('bound-close') == 1 and calls[-1] == 'bound-close'
    for step in ('supervisor-close', 'registry-close', 'gate-close'):
        assert calls.count(step) <= 1
    assert result.execution_authorized is False and result.full_preflight_verified is False


@pytest.mark.parametrize('fault', [None, 'legacy', 'confirmation', 'source', 'dirty', 'foreign-project', 'writable'])
def test_protected_combined_admitted_plan_refuses_wrong_scope(monkeypatch, tmp_path, fault):
    import os

    candidate = subject.CombinedDeploymentPlan(plan())
    target = tmp_path / 'combined-deployment.json'
    target.write_bytes(candidate.encode())
    monkeypatch.setattr(subject, '_PLAN_DIR', tmp_path)
    monkeypatch.setattr(
        subject,
        'read_authority_file',
        lambda directory, name: plan().encode() if fault == 'legacy' else target.read_bytes(),
    )
    monkeypatch.setattr(
        subject.os, 'statvfs', lambda path: SimpleNamespace(f_flag=0 if fault == 'writable' else os.ST_RDONLY)
    )
    monkeypatch.setenv(
        'KAORI_COMBINED_RESULT_DEPLOYMENT_CONFIRMATION', candidate.fingerprint if fault != 'confirmation' else '0' * 64
    )

    def git(args, **kwargs):
        if args[-1] == 'HEAD':
            return (plan().source if fault != 'source' else 'a' * 40).encode()
        assert args[-3:] == ['status', '--porcelain', '--untracked-files=all']
        return b'?? dirty' if fault == 'dirty' else b''

    monkeypatch.setattr(subject.subprocess, 'check_output', git)
    p = PROJECT if fault != 'foreign-project' else 'kaori-dev-fresh-vscode-' + '0' * 16
    if fault is None:
        assert subject.read_combined_admitted_plan(p, 2) == candidate
    else:
        with pytest.raises(ValueError):
            subject.read_combined_admitted_plan(p, 2)


@pytest.mark.parametrize('dispatch', [False, True])
def test_supervisor_unknown_dispatched_result_not_retryable(monkeypatch, dispatch):
    from scripts.devcontainer import worker_combined_technical_native_parent as native

    now = datetime.now(UTC)
    s = object.__new__(native.PreparedCombinedSupervisor)
    s.used = s.closed = False
    s.ready_at = now
    s.clock = lambda: now
    s.current = lambda: True
    s.witness_coordinator = None
    s.groups = ()
    s.registry = SimpleNamespace(issue=lambda: ('proof',) if dispatch else None)
    s.owner = s.bound = s.reservation = s.publication = s.observer = object()
    s.read_pins = lambda: None
    s.projection = SimpleNamespace(target=SimpleNamespace(targets=()))
    s.worker = SimpleNamespace(image_id='sha256:' + 'e' * 64)
    s.decisions = SimpleNamespace(
        capture_observation=lambda *a, **kw: SimpleNamespace(paired=SimpleNamespace(measured_at=now)),
        run=lambda *a, **kw: (SimpleNamespace(binding=object()), SimpleNamespace(evidence=object())),
    )
    closed = []
    s.close = lambda: closed.append(True) or True
    monkeypatch.setattr(native, 'verify_combined_attempt_admission', lambda **kw: None)
    monkeypatch.setattr(native, 'CombinedNativePorts', lambda *a, **kw: object())

    def lost(*args, **kwargs):
        raise RuntimeError('synthetic lost response')

    monkeypatch.setattr(native, 'run_combined_preflight', lost)
    outcome = s.execute()
    assert outcome.status == ('reconciliation_required' if dispatch else 'refused')
    assert s.used and closed == [True]
    assert s.execute().status == 'refused'
    assert closed == [True]


def test_full_supervisor_refuses_changed_preparation_before_registry_issue(monkeypatch):
    from scripts.devcontainer import worker_combined_technical_native_parent as native

    now = datetime.now(UTC)
    s = object.__new__(native.PreparedCombinedSupervisor)
    s.used = s.closed = False
    s.ready_at = now
    s.current = lambda: True
    s.groups = ()
    s.bound = object()
    s.owner = SimpleNamespace(request_fingerprint=REQ)
    s.projection = object()
    attempted = []

    def requalify(bound, fingerprint, projection):
        assert (bound, fingerprint, projection) == (s.bound, REQ, s.projection)
        attempted.append('preparation')
        raise ValueError('qualified package changed')

    s.witness_coordinator = SimpleNamespace(require_full_preparation=requalify)
    s.registry = SimpleNamespace(issue=lambda: attempted.append('registry-issue'))
    s.close = lambda: attempted.append('cleanup') or True
    result = s.execute()
    assert result.status == 'refused'
    assert attempted == ['preparation', 'cleanup']
    assert s.execute().status == 'refused'
    assert attempted == ['preparation', 'cleanup']
