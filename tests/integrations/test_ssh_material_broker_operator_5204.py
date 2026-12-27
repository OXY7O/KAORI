"""Broker deploy transport/custody boundaries; synthetic appointment, no live provider."""

import socket
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.bootstrap.ssh_material_broker import material_broker_install_fingerprint
from app.bootstrap.ssh_material_broker_preparation import MaterialBrokerInstallIntent
from scripts import ssh_material_broker_recovery as recovery
from scripts.devcontainer import portable_ssh_material_broker as launcher
from scripts.devcontainer import worker_broker_plan_transport as wire
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from tests.integrations.test_ssh_material_broker_5204 import _selection
from tests.unit.test_worker_authority_principals_6460 import fixture


@pytest.fixture
def prepared(monkeypatch):
    p, _ = fixture()
    selected = _selection()
    p = replace(p, cluster=selected.deployment.transit.cluster_id)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()
    now = datetime.now(UTC)
    intent = MaterialBrokerInstallIntent(
        material_broker_install_fingerprint(selected, project=p.project, public_key=key),
        wire.key_pin(key),
        'a' * 64,
        'b' * 64,
        ('c' * 64, 'd' * 64, 'e' * 64),
        'f' * 64,
        min(selected.deployment.expires_at, now + timedelta(seconds=30)),
    )
    monkeypatch.setattr(wire, 'resolve_deployment_authority', lambda *_, **__: selected.deployment)
    return p, selected, key, intent, now


@pytest.mark.parametrize('drift', ['none', 'nonce', 'key', 'scope', 'expired', 'extra'])
def test_private_plan_wire_exact(prepared, drift):
    p, selected, key, intent, now = prepared
    nonce = '1' * 64
    raw = wire.encode_plan(p, nonce, selected, intent)
    if drift == 'nonce':
        nonce = '2' * 64
    elif drift == 'key':
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()
    elif drift == 'scope':
        p = replace(p, connection_id=p.connection_id + 1)
    elif drift == 'expired':
        now = intent.expires_at
    elif drift == 'extra':
        raw = raw[:-1] + b',"extra":1}'
    assert (wire.decode_plan(raw, p, nonce, key, now=now) is not None) == (drift == 'none')


def bound():
    p, _ = fixture()
    scope = {
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
    }
    return BoundLedger(
        p.project,
        p.cluster,
        'a' * 40,
        'b' * 40,
        'sha256:' + 'c' * 64,
        '/some/source',
        p.connection_id,
        1,
        scope,
        b'',
        b'',
        b'',
        lambda: None,
    )


def test_role_jobs_never_comingle_credentials():
    b = bound()
    proof = launcher.plan_job(b, 'a' * 64, 'prove')
    reader = launcher.plan_job(b, 'a' * 64, 'read')
    native = launcher.recovery_job(b)

    def joined(args):
        return ' '.join(args)

    for args in (proof, reader, native):
        assert 'ssh-material-broker/identity.pem' not in joined(args)
        assert 'docker.sock' not in joined(args)
        assert 'ssh-material-broker/public.pem' in joined(args)
    assert 'reviewer/identity.pem' in joined(proof) and 'postgresql-runtime.json' not in joined(proof)
    assert 'postgresql-runtime.json' in joined(reader) and 'reviewer/identity.pem' not in joined(reader)
    assert 'postgresql-runtime.json' not in joined(native) and 'reviewer/identity.pem' not in joined(native)
    assert 'broker-exchange' in joined(native) and '--tty' in native


@pytest.mark.parametrize('drift', ['none', 'stale', 'not_confirmed', 'wrong_native_fingerprint'])
def test_native_callback_requalifies_exact_snapshot(prepared, monkeypatch, drift):
    p, selected, key, intent, _ = prepared
    obj = recovery.BrokerRecovery(p, key, (selected, intent), confirmed=drift != 'not_confirmed')
    reads = 0
    calls = []

    def request(*_):
        nonlocal reads
        reads += 1
        if drift == 'stale' and reads > 1:
            return selected, replace(intent, source_evidence_sha256='0' * 64)
        return selected, intent

    def install(selection, **kw):
        assert selection == selected
        for _ in range(2):
            if not kw['authority_current'](
                '0' * 64 if drift == 'wrong_native_fingerprint' else intent.install_fingerprint
            ):
                raise ValueError
            calls.append(True)

    monkeypatch.setattr(recovery, 'request_current', request)
    monkeypatch.setattr(recovery, 'install_material_broker', install)
    if drift == 'none':
        obj.enroll(cast(recovery.KV2HTTPTransport, None), 'synthetic')
        assert obj.installed and len(calls) == 2
    else:
        with pytest.raises(ValueError):
            obj.enroll(cast(recovery.KV2HTTPTransport, None), 'synthetic')
        assert not obj.installed and not calls


def test_private_socket_one_use_nonce(tmp_path):
    path = tmp_path / 'socket'
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)
    stop = threading.Event()
    seen = []
    thread = threading.Thread(
        target=launcher.serve, args=(server, stop, lambda nonce: seen.append(nonce) or b'plan'), daemon=True
    )
    thread.start()

    def ask(raw):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.settimeout(3)
            c.connect(str(path))
            c.sendall(raw)
            c.shutdown(socket.SHUT_WR)
            return c.recv(100)

    try:
        assert ask(b'a' * 64) == b'plan'
        assert ask(b'a' * 64) == b''
        assert ask(b'../bad') == b''
        assert seen == ['a' * 64]
    finally:
        stop.set()
        thread.join(timeout=2)
        server.close()


def test_create_only_identity_requires_reconciliation(tmp_path, monkeypatch):
    # Real OpenSSL key bytes are generated only under the disposable test
    # directory. Existing folder must not permit a new key after an attempt.
    import os

    folder = tmp_path / 'identity'
    # UID 1000 is exact in the native DevContainer test.
    if os.geteuid() != 1000:
        pytest.skip('requires native UID 1000')
    old = os.umask(0o077)
    try:
        pub = launcher.identity(folder)
        assert launcher.identity(folder) == pub
        (folder / 'attempted').write_text('fixture')
        with pytest.raises(ValueError):
            launcher.identity(folder)
    finally:
        os.umask(old)


def test_broker_reconcile_classifies_only_absent_or_complete(prepared, monkeypatch):
    from types import SimpleNamespace

    from app.bootstrap import ssh_material_broker as service

    p, selected, key, _, _ = prepared
    plan = service.material_broker_plan(selected, project=p.project)
    enrollment = service.material_broker_enrollment(plan, cluster_id=p.cluster, public_key=key)
    transport = SimpleNamespace(
        endpoint=service.native.ENDPOINT,
        namespace='',
        _request=lambda *a, **k: (200, {'data': {'keys': [enrollment.role]}}),
    )
    records = {}
    mounts = {}
    monkeypatch.setattr(service.native, '_require_current_cluster', lambda *a, **k: None)
    monkeypatch.setattr(service.native, '_verify_internal_audit', lambda *a, **k: None)

    def metadata(t, token, path):
        return (
            {'kaori-automation/': {'type': 'kv', 'options': {'version': '2'}}}
            if path.endswith('mounts')
            else mounts
            if path.endswith('auth')
            else {}
        )

    monkeypatch.setattr(service.native, '_read_metadata', metadata)

    def data(t, token, path):
        return {'policies': ['root'], 'identity_policies': []} if path.endswith('lookup-self') else records.get(path)

    monkeypatch.setattr(service.native, '_data', data)
    monkeypatch.setattr(service.native, '_write', lambda *a, **k: pytest.fail('reconciliation must never write'))
    kwargs = dict(
        project=p.project,
        public_key=key,
        transport=transport,
        bootstrap_root='synthetic',
        authority_current=lambda ref: (
            ref == service.material_broker_install_fingerprint(selected, project=p.project, public_key=key)
        ),
    )
    assert service.reconcile_material_broker_install(selected, **kwargs) == 'absent'
    records['/v1/sys/policies/acl/' + plan.parent_policy] = {'policy': plan.parent_acl}
    with pytest.raises(service.SecretProviderError):
        service.reconcile_material_broker_install(selected, **kwargs)
    records['/v1/sys/policies/acl/' + plan.child_policy] = {'policy': plan.child_acl}
    records['/v1/auth/token/roles/' + plan.child_policy] = {**plan.child_role, 'name': plan.child_policy}
    records['/v1/auth/' + enrollment.mount + '/config'] = enrollment.config
    records['/v1/auth/' + enrollment.mount + '/role/' + enrollment.role] = enrollment.role_config
    mounts[enrollment.mount + '/'] = {'type': 'jwt'}
    assert service.reconcile_material_broker_install(selected, **kwargs) == 'complete'
    records['/v1/sys/policies/acl/' + plan.parent_policy] = {'policy': 'wrong'}
    with pytest.raises(service.SecretProviderError):
        service.reconcile_material_broker_install(selected, **kwargs)
    records['/v1/sys/policies/acl/' + plan.parent_policy] = {'policy': plan.parent_acl}
    kwargs['authority_current'] = lambda _: False
    with pytest.raises(service.SecretProviderError):
        service.reconcile_material_broker_install(selected, **kwargs)


def test_explicit_reconcile_retains_original_identity_and_attempt(tmp_path):
    import os

    if os.geteuid() != 1000:
        pytest.skip('requires native UID 1000')
    folder = tmp_path / 'broker'
    with pytest.raises(ValueError):
        launcher.identity(folder, reconcile=True)
    old = os.umask(0o077)
    try:
        pub = launcher.identity(folder)
        launcher._exclusive_file(folder / 'attempted', b'a' * 40 + b'\n')
        attempt = (folder / 'attempted').stat()
        assert launcher.identity(folder, reconcile=True) == pub
        assert (folder / 'attempted').stat().st_ino == attempt.st_ino
        with pytest.raises(ValueError):
            launcher.identity(folder)
        launcher._exclusive_file(folder / 'reconcile-attempted', b'b' * 40 + b'\n')
        with pytest.raises(ValueError):
            launcher.identity(folder, reconcile=True)
    finally:
        os.umask(old)


def test_consumer_budget_covers_sequential_producer_work(prepared, monkeypatch):
    p, _, key, _, _ = prepared

    class Peer:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def settimeout(self, seconds):
            # Two subprocesses and three guarded Debug scope checks may be sequential.
            assert seconds >= 40 + 40 + 3 * 12

        def connect(self, path):
            pass

        def sendall(self, raw):
            pass

        def shutdown(self, mode):
            pass

        def recv(self, size):
            return b''

    monkeypatch.setattr(recovery.socket, 'socket', lambda *args: Peer())
    monkeypatch.setattr(recovery, 'decode_plan', lambda *args, **kw: None)
    recovery.request_current(p, key)


def test_plan_failure_reports_timeout_stage_without_private_payload(monkeypatch):
    import subprocess

    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired(['fixture-sensitive-argument'], kwargs['timeout'])

    monkeypatch.setattr(launcher.subprocess, 'run', fail)
    with pytest.raises(ValueError, match='reviewer-proof-timeout') as exc:
        launcher.read_plan(bound(), 'a' * 64)
    assert 'fixture-sensitive-argument' not in str(exc.value)


@pytest.mark.parametrize('state', ['absent', 'complete', 'partial'])
def test_reconcile_enrollment_never_replays_existing_provider_state(prepared, monkeypatch, state):
    p, selected, key, intent, _ = prepared
    obj = recovery.BrokerRecovery(p, key, (selected, intent), confirmed=True, reconcile=True)
    monkeypatch.setattr(recovery, 'request_current', lambda *a: (selected, intent))

    def classify(*args, **kwargs):
        assert kwargs['authority_current'](intent.install_fingerprint)
        if state == 'partial':
            raise ValueError
        return state

    installs = []
    monkeypatch.setattr(recovery, 'reconcile_material_broker_install', classify)
    monkeypatch.setattr(recovery, 'install_material_broker', lambda *a, **k: installs.append(True))
    if state == 'partial':
        with pytest.raises(ValueError):
            obj.enroll(None, 'synthetic')  # type: ignore[arg-type]
        assert not obj.installed and not installs
    else:
        obj.enroll(None, 'synthetic')  # type: ignore[arg-type]
        assert obj.installed and installs == ([True] if state == 'absent' else [])


@pytest.mark.parametrize('qualified', [True, False])
def test_broker_reader_uses_same_final_locked_snapshot(prepared, monkeypatch, qualified):
    from types import SimpleNamespace

    p, selected, key, intent, _ = prepared
    scope = dict(
        connection_id=p.connection_id, maker_id=7, checker_id=9, request_fingerprint=intent.request_fingerprint
    )
    ledger = object()
    calls = []
    session = SimpleNamespace(
        in_transaction=lambda: False, new=set(), dirty=set(), deleted=set(), rollback=lambda: calls.append('rollback')
    )
    monkeypatch.setattr(wire, 'db', SimpleNamespace(session=lambda: session))
    monkeypatch.setattr(wire, 'verify_role_proof', lambda *a, **k: True)
    monkeypatch.setattr(wire, 'begin_security_review_transaction', lambda: calls.append('begin'))
    monkeypatch.setattr(wire, '_discover_runtime_ledger_scope', lambda **kw: scope)
    monkeypatch.setattr(
        wire, '_prepare_material_broker_snapshot', lambda **kw: (selected, intent, ledger) if qualified else None
    )
    monkeypatch.setattr(wire, '_wire', lambda actual, *a: calls.append(actual) or b'final-ledger')
    monkeypatch.setattr(wire, 'decode_bound_ledger', lambda *a, **kw: ledger)
    monkeypatch.setattr(wire, 'read_protected_appointment', lambda **kw: p)
    nonce = '1' * 64
    proof = wire.RoleProof(b'proof', b'signature', nonce)

    result = wire.read_current(p, (), nonce, key, proof)

    assert result == (wire.encode_plan(p, nonce, selected, intent) if qualified else None)
    assert calls == (['begin', ledger, 'rollback'] if qualified else ['begin', 'rollback'])


@pytest.mark.parametrize('remaining, expected', [(719, False), (720, True), (721, True)])
def test_initial_plan_budget_denies_short_window_before_custody_marker(remaining, expected):
    from scripts.devcontainer.broker_plan_limits import has_broker_budget

    now = datetime.now(UTC)
    assert has_broker_budget(now + timedelta(seconds=remaining), now=now, stage='initial') is expected


@pytest.mark.parametrize('remaining, expected', [(479, False), (480, True), (481, True)])
def test_pre_quorum_budget_denies_late_recovery(remaining, expected):
    from scripts.devcontainer.broker_plan_limits import has_broker_budget

    now = datetime.now(UTC)
    assert has_broker_budget(now + timedelta(seconds=remaining), now=now, stage='pre-quorum') is expected


def test_explicit_checkpoint_preserves_both_markers_and_refuses_replay(tmp_path):
    import os

    if os.geteuid() != 1000:
        pytest.skip('requires native UID 1000')
    folder = tmp_path / 'broker'
    old = os.umask(0o077)
    try:
        pub = launcher.identity(folder)
        original = b'a' * 40 + b'\n'
        reconcile = b'b' * 40 + b'\n'
        launcher._exclusive_file(folder / 'attempted', original)
        launcher._exclusive_file(folder / 'reconcile-attempted', reconcile)
        with pytest.raises(ValueError):
            launcher.identity(folder, reconcile=True)
        assert launcher.identity(folder, reconcile=True, resume=True) == pub
        assert (folder / 'attempted').read_bytes() == original
        assert (folder / 'reconcile-attempted').read_bytes() == reconcile
        launcher._exclusive_file(folder / 'resume-attempted', b'checkpoint')
        with pytest.raises(ValueError):
            launcher.identity(folder, reconcile=True, resume=True)
    finally:
        os.umask(old)


def test_resume_checkpoint_binds_custody_and_exact_current_plan(prepared):
    import json

    p, selected, key, intent, _ = prepared
    b = bound()
    assert b.project == p.project
    plan = wire.encode_plan(p, '1' * 64, selected, intent)
    first = launcher.resume_checkpoint(b, b'a' * 40 + b'\n', b'b' * 40 + b'\n', b'public-pem', plan)
    value = json.loads(first)
    assert value['schema'] == 'kaori.automation.broker_resume_checkpoint.v1'
    assert value['source'] == b.source and value['connection_id'] == b.connection_id
    assert value['install_fingerprint'] == intent.install_fingerprint
    assert value['acknowledgement_fingerprint'] == intent.acknowledgement_fingerprint
    assert selected.path.encode() not in first
    assert launcher.resume_checkpoint(b, b'a' * 40 + b'\n', b'b' * 40 + b'\n', b'other-pem', plan) != first
