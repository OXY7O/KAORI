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
